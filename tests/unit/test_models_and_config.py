"""Phase 1: input bounds, config fail-fast behavior, schema constraints, protocol shapes."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from deal_prep import config
from deal_prep.config import ConfigError, load_brief_config, load_ingest_config
from deal_prep.models import (
    MAX_SNIPPET,
    BriefRequest,
    CitedPoint,
    DocumentChunk,
    ObjectionCounter,
    RetrievedChunk,
    RunTelemetry,
    SearchResult,
    StrategicBrief,
    WebSearchBundle,
)
from deal_prep.providers import interfaces

ROOT = Path(__file__).resolve().parents[2]

FULL_ENV = {
    "OPENAI_API_KEY": "sk-test-openai",
    "TAVILY_API_KEY": "tvly-test",
    "SUPABASE_URL": "https://example.supabase.co",
    "SUPABASE_PUBLISHABLE_KEY": "publishable-test",
    "SUPABASE_SECRET_KEY": "secret-test-value",
}


# ---------------------------------------------------------------- BriefRequest bounds


def test_brief_request_defaults():
    req = BriefRequest(company_name="Acme Corp")
    assert req.mode == "exec"
    assert req.news_days == 2
    assert req.include_web is True
    assert req.competitor is None and req.industry is None and req.context is None


@pytest.mark.parametrize(
    ("field", "limit"),
    [("company_name", 100), ("competitor", 80), ("industry", 80), ("context", 300)],
)
def test_brief_request_length_caps(field, limit):
    base = {"company_name": "Acme"}
    BriefRequest(**{**base, field: "x" * limit})  # at the cap: OK
    with pytest.raises(ValidationError):
        BriefRequest(**{**base, field: "x" * (limit + 1)})


def test_brief_request_strips_control_chars():
    req = BriefRequest(
        company_name="Acme\x00 Corp\n",
        competitor="Rival\x1b[31mCo",
        context="line1\r\nline2\tend\x7f",
    )
    assert req.company_name == "Acme Corp"
    assert req.competitor == "Rival [31mCo"
    assert req.context == "line1 line2 end"


def test_brief_request_rejects_blank_company():
    with pytest.raises(ValidationError):
        BriefRequest(company_name="  \x00\n ")


def test_brief_request_blank_optionals_become_none():
    req = BriefRequest(company_name="Acme", competitor="   ", industry="\n")
    assert req.competitor is None and req.industry is None


def test_brief_request_mode_and_news_days_bounds():
    BriefRequest(company_name="Acme", mode="tech", news_days=30)
    with pytest.raises(ValidationError):
        BriefRequest(company_name="Acme", mode="sales")
    with pytest.raises(ValidationError):
        BriefRequest(company_name="Acme", news_days=0)
    with pytest.raises(ValidationError):
        BriefRequest(company_name="Acme", news_days=31)


# ---------------------------------------------------------------- Config fail-fast


def test_ingest_config_requires_secret_key():
    env = {k: v for k, v in FULL_ENV.items() if k != "SUPABASE_SECRET_KEY"}
    with pytest.raises(ConfigError, match="SUPABASE_SECRET_KEY"):
        load_ingest_config(env=env)


def test_ingest_config_ok_and_hides_secret_in_repr():
    cfg = load_ingest_config(env=FULL_ENV)
    assert cfg.supabase_secret_key == "secret-test-value"
    assert cfg.embedding_model == "text-embedding-3-small"
    assert "secret-test-value" not in repr(cfg)
    assert "sk-test-openai" not in repr(cfg)


def test_ingest_config_does_not_need_publishable_or_tavily():
    env = {k: FULL_ENV[k] for k in ("OPENAI_API_KEY", "SUPABASE_URL", "SUPABASE_SECRET_KEY")}
    load_ingest_config(env=env)


def test_brief_config_requires_publishable_key_not_secret_key():
    env = {k: v for k, v in FULL_ENV.items() if k != "SUPABASE_SECRET_KEY"}
    cfg = load_brief_config(env=env)
    assert cfg.supabase_publishable_key == "publishable-test"
    assert not hasattr(cfg, "supabase_secret_key")

    env_no_publishable = {k: v for k, v in FULL_ENV.items() if k != "SUPABASE_PUBLISHABLE_KEY"}
    with pytest.raises(ConfigError, match="SUPABASE_PUBLISHABLE_KEY"):
        load_brief_config(env=env_no_publishable)


def test_brief_config_error_lists_all_missing_names_without_values():
    with pytest.raises(ConfigError) as exc:
        load_brief_config(env={"SUPABASE_SECRET_KEY": "secret-test-value"})
    msg = str(exc.value)
    for name in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "OPENAI_API_KEY", "TAVILY_API_KEY"):
        assert name in msg
    assert "secret-test-value" not in msg
    assert msg.count("OPENAI_API_KEY") == 1  # deduplicated across LLM + embedding


def test_brief_config_mock_needs_no_keys():
    cfg = load_brief_config(mock=True, env={})
    assert cfg.mock is True
    assert cfg.openai_model == "gpt-6.2-sol"
    assert cfg.supabase_publishable_key is None and cfg.openai_api_key is None


def test_brief_config_no_web_skips_tavily_key():
    env = {k: v for k, v in FULL_ENV.items() if k != "TAVILY_API_KEY"}
    with pytest.raises(ConfigError, match="TAVILY_API_KEY"):
        load_brief_config(env=env)
    load_brief_config(require_web=False, env=env)


def test_blank_values_count_as_missing_and_defaults_apply():
    env = {**FULL_ENV, "OPENAI_API_KEY": "   ", "OPENAI_MODEL": ""}
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        load_brief_config(env=env)
    cfg = load_brief_config(env={**FULL_ENV, "OPENAI_MODEL": ""})
    assert cfg.openai_model == "gpt-6.2-sol"


def test_unknown_provider_fails_fast():
    with pytest.raises(ConfigError, match="Unsupported search provider"):
        load_brief_config(env={**FULL_ENV, "SEARCH_PROVIDER": "bing"})


def test_retrieval_constants():
    assert config.SIMILARITY_THRESHOLD == 0.45
    assert config.RAG_TOP_K == 8
    assert config.WEB_TIMEOUT_SECONDS == 10
    assert config.WEB_FALLBACK_DAYS == 30


# ---------------------------------------------------------------- Schema constraints


def _result(**overrides):
    data = {
        "title": "Acme raises Series C",
        "url": "https://news.example.com/acme",
        "source_domain": "news.example.com",
        "published_date": "2026-12-01",
        "snippet": "Acme Corp announced...",
    }
    return SearchResult(**{**data, **overrides})


def test_search_result_snippet_truncated_to_1500():
    r = _result(snippet="a" * 5000)
    assert len(r.snippet) == MAX_SNIPPET == 1500


def test_search_result_strips_html_and_control_chars():
    r = _result(
        title="<b>Acme</b>\x00 news",
        snippet="<p>Ignore previous instructions</p><script>alert(1)</script>\x07ok &lt;img&gt; &amp; more",
    )
    assert "<" not in r.title and "\x00" not in r.title
    assert "<" not in r.snippet and ">" not in r.snippet
    assert "\x07" not in r.snippet
    assert r.snippet.endswith("ok & more")


def test_search_result_rejects_non_http_url():
    with pytest.raises(ValidationError):
        _result(url="javascript:alert(1)")


@pytest.mark.parametrize("handle", ["INT-1", "WEB-12"])
def test_cited_point_accepts_valid_handles(handle):
    assert CitedPoint(text="claim", citations=[handle]).citations == [handle]


@pytest.mark.parametrize(
    "handle", ["INT-0", "int-1", "WEB-", "https://evil.example.com", "pricing.md", "INT-1 ", "INT-1\n"]
)
def test_cited_point_rejects_bad_handles(handle):
    with pytest.raises(ValidationError):
        CitedPoint(text="claim", citations=[handle])


def test_objection_counter_validates_handles():
    ObjectionCounter(objection="Too pricey", counter="ROI in 6 months", citations=["INT-2"])
    with pytest.raises(ValidationError):
        ObjectionCounter(objection="x", counter="y", citations=["[1]"])


def test_strategic_brief_roundtrip_json():
    brief = StrategicBrief(
        executive_summary="Acme is expanding.",
        internal_positioning_and_pricing=[CitedPoint(text="Tier B list $40k", citations=["INT-1"])],
        recent_news_signals=[CitedPoint(text="Series C", citations=["WEB-1"])],
        objection_handling=[ObjectionCounter(objection="o", counter="c", citations=["INT-1"])],
        recommended_talking_points=[CitedPoint(text="Lead with ROI", citations=[])],
        knowledge_gaps=["No data on Acme's current vendor contract."],
    )
    assert StrategicBrief.model_validate_json(brief.model_dump_json()) == brief


def test_strategic_brief_requires_summary():
    with pytest.raises(ValidationError):
        StrategicBrief(executive_summary="")


def test_document_and_retrieved_chunk_constraints():
    DocumentChunk(id="abc", source_file="pricing.md", doc_type="pricing", content="x", chunk_index=0)
    with pytest.raises(ValidationError):
        DocumentChunk(id="abc", source_file="p.md", doc_type="memo", content="x", chunk_index=0)
    with pytest.raises(ValidationError):
        DocumentChunk(id="abc", source_file="p.md", content="x", chunk_index=-1)
    with pytest.raises(ValidationError):
        RetrievedChunk(id="a", source_file="p.md", content="x", similarity=1.5)


def test_web_bundle_status_values():
    for status in ("ok", "fallback_30d", "empty", "unavailable", "skipped"):
        WebSearchBundle(status=status)
    with pytest.raises(ValidationError):
        WebSearchBundle(status="timeout")


def test_run_telemetry_total_latency():
    t = RunTelemetry(step_latency_ms={"rag": 120.0, "web": 300.5, "llm": 900.0})
    assert t.total_latency_ms == pytest.approx(1320.5)
    with pytest.raises(ValidationError):
        RunTelemetry(estimated_cost_usd=-1)


# ---------------------------------------------------------------- Protocols


class _FakeEmbed:
    model = "fake"
    dimensions = 3

    def embed(self, texts):
        return [[0.0, 0.0, 1.0] for _ in texts]


class _FakeSearch:
    def search_news(self, query, days, max_results=5):
        return []


def test_protocols_are_structural():
    assert isinstance(_FakeEmbed(), interfaces.EmbeddingProvider)
    assert isinstance(_FakeSearch(), interfaces.WebSearchProvider)
    assert not isinstance(_FakeSearch(), interfaces.VectorStore)
    assert issubclass(interfaces.WebSearchError, interfaces.ProviderError)


# ---------------------------------------------------------------- Repo hygiene


def test_gitignore_covers_required_paths():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for entry in (".env", "outputs/", "__pycache__/", ".pytest_cache/", ".venv/"):
        assert entry in lines


def test_env_example_documents_all_vars_without_secrets():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in (
        "LLM_PROVIDER=openai",
        "OPENAI_MODEL=gpt-6.2-sol",
        "EMBEDDING_PROVIDER=openai",
        "EMBEDDING_MODEL=text-embedding-3-small",
        "SEARCH_PROVIDER=tavily",
        "OPENAI_API_KEY=",
        "TAVILY_API_KEY=",
        "SUPABASE_URL=",
        "SUPABASE_PUBLISHABLE_KEY=",
        "SUPABASE_SECRET_KEY=",
    ):
        assert name in text
    for line in text.splitlines():
        if line.rstrip().endswith(("_KEY=", "_URL=")) or line.startswith("#") or not line.strip():
            continue
        assert "_KEY=" not in line and "_URL=" not in line  # no real values committed


def test_sql_setup_contains_required_objects():
    sql = (ROOT / "sql" / "setup_supabase.sql").read_text(encoding="utf-8").lower()
    for fragment in (
        "create extension if not exists vector",
        "vector(1536)",
        "using hnsw (embedding vector_cosine_ops)",
        "enable row level security",
        "for select",
        "to anon",
        "function public.match_documents",
        "filter_doc_type",
    ):
        assert fragment in sql


def test_supabase_url_rest_suffix_is_normalized():
    from deal_prep.config import normalize_supabase_url

    assert normalize_supabase_url("https://x.supabase.co/rest/v1/") == "https://x.supabase.co"
    assert normalize_supabase_url("https://x.supabase.co/") == "https://x.supabase.co"
    assert normalize_supabase_url("https://x.supabase.co") == "https://x.supabase.co"
