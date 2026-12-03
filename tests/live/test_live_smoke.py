"""Opt-in live smoke tests (real OpenAI, Supabase, Tavily). Costs a few cents per run.

Run: pytest tests/live -m live -v
Prereqs: .env filled in, sql/setup_supabase.sql executed, `python -m deal_prep ingest data/docs --rebuild`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from deal_prep import cli
from deal_prep.config import SIMILARITY_THRESHOLD, ConfigError, load_brief_config, load_ingest_config

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = ROOT / "data" / "docs"
TARGET_COMPANY = "Snowflake"  # real public company -> live news exists
# CloudNova is a synthetic competitor (battlecard in data/docs). It goes in the private --context
# (RAG only): as a public --competitor it would be appended to the outbound news query and drown it.
CONTEXT = "Competing against CloudNova, who offered cloud credits; CFO is focused on cost."

INT_RENDERED = re.compile(r"^`\[Internal: (?P<file>[^\]§]+?\.md)(?: §[^\]]+)?\]`$")
WEB_RENDERED = re.compile(r"^\[(?P<domain>[a-z0-9.-]+), (?P<date>\d{4}-\d{2}-\d{2}|n\.d\.)\]\(https?://\S+\)$")


@pytest.fixture(autouse=True)
def _project_root(monkeypatch):
    """Resolve .env and outputs/ from the project root, like a real CLI invocation."""
    monkeypatch.chdir(ROOT)


@pytest.fixture(scope="module")
def brief_providers():
    from deal_prep.providers.factory import build_brief_providers

    try:
        config = load_brief_config(require_web=False, env=None)
    except ConfigError as exc:
        pytest.skip(f"live config missing: {exc}")
    return build_brief_providers(config, include_web=False)


def _search(providers, query: str, top_k: int = 5):
    vector = providers.embedder.embed([query])[0]
    return providers.store.search(vector, threshold=SIMILARITY_THRESHOLD, top_k=top_k)


# ----------------------------------------------------------------------------- retrieval


@pytest.mark.parametrize(
    ("query", "expected_file"),
    [
        ("CloudNova Analytics competitive battlecard differentiation", "battlecard_cloudnova.md"),
        ("volume discount approval matrix and deal desk thresholds", "pricing_volume_discount_rules.md"),
        ("SOC 2, SSO and security compliance of the core platform", "product_spec_integrations_security.md"),
    ],
)
def test_match_documents_retrieves_expected_doc(brief_providers, query, expected_file):
    chunks = _search(brief_providers, query)
    assert chunks, f"no chunks >= {SIMILARITY_THRESHOLD} for {query!r} (did you run ingest --rebuild?)"
    assert chunks[0].source_file == expected_file
    assert all(c.similarity >= SIMILARITY_THRESHOLD for c in chunks)
    assert all((DOCS_DIR / c.source_file).is_file() for c in chunks)


def test_irrelevant_query_returns_nothing_above_threshold(brief_providers):
    assert _search(brief_providers, "chocolate cake recipe with buttercream frosting") == []


def test_publishable_key_cannot_write():
    """RLS must reject writes made with the read-only publishable key (guardrail 3)."""
    from supabase import create_client

    config = load_brief_config(require_web=False)
    anon = create_client(config.supabase_url, config.supabase_publishable_key)
    row = {"id": "live-test-rls-probe", "source_file": "rls_probe.md", "doc_type": "general",
           "section_header": "", "content": "probe", "metadata": {}, "embedding": [0.001] * 1536}
    try:
        anon.table("documents").insert(row).execute()
    except Exception:
        return  # expected: RLS violation
    # Insert unexpectedly succeeded: clean up with the secret key, then fail loudly.
    secret = create_client(load_ingest_config().supabase_url, load_ingest_config().supabase_secret_key)
    secret.table("documents").delete().eq("id", row["id"]).execute()
    pytest.fail("publishable key was able to INSERT into documents; check RLS policies")


# ----------------------------------------------------------------------------- end-to-end


def test_live_brief_end_to_end_cites_and_saves(capsys):
    try:
        load_brief_config()
    except ConfigError as exc:
        pytest.skip(f"live config missing: {exc}")

    code = cli.main(["brief", TARGET_COMPANY, "--context", CONTEXT, "--format", "json", "--trace"])
    captured = capsys.readouterr()
    assert code == 0, captured.err

    saved = re.search(r"saved: (\S+)", captured.err)
    assert saved, captured.err
    path = ROOT / saved.group(1)
    assert path.is_file() and path.parent.name == "outputs"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload == json.loads(captured.out)

    brief, citations = payload["brief"], payload["citations"]
    assert brief["executive_summary"].strip()

    # Every handle the brief uses is hydrated deterministically, with the right shape.
    used = {h for section in ("internal_positioning_and_pricing", "recent_news_signals",
                              "objection_handling", "recommended_talking_points")
            for item in brief[section] for h in item["citations"]}
    assert used <= set(citations)
    for handle in used:
        rec = citations[handle]
        if handle.startswith("INT-"):
            m = INT_RENDERED.match(rec["rendered"])
            assert m and (DOCS_DIR / m.group("file")).is_file(), rec
            assert rec["similarity"] >= SIMILARITY_THRESHOLD
        else:
            m = WEB_RENDERED.match(rec["rendered"])
            assert m and m.group("domain") == rec["source_domain"], rec

    # Section handle rules (guardrail 6) hold on real model output.
    pricing = [h for p in brief["internal_positioning_and_pricing"] for h in p["citations"]]
    news = [h for p in brief["recent_news_signals"] for h in p["citations"]]
    assert pricing and all(h.startswith("INT-") for h in pricing)
    assert all(h.startswith("WEB-") for h in news)

    # Live web + provenance + cost telemetry.
    prov, trace = payload["provenance"], payload["trace"]
    assert prov["web_status"] in {"ok", "fallback_30d"}, trace["web_error"]
    assert news, "expected at least one WEB-* citation in recent_news_signals"
    assert trace["web_query"] == f'"{TARGET_COMPANY}"'  # firewall: private context never leaves
    assert any(c["source_file"] == "battlecard_cloudnova.md" for c in citations.values()
               if c["type"] == "internal")
    assert prov["internal_chunk_count"] > 0
    assert trace["telemetry"]["prompt_tokens"] > 0
    assert trace["telemetry"]["estimated_cost_usd"] > 0
