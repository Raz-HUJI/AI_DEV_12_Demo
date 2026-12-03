"""Offline Streamlit UI tests (AppTest) + static import-boundary checks. $0 API cost, no network."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from deal_prep.core.orchestrator import BriefOrchestrator
from deal_prep.ui.auth import check_passcode

ROOT = Path(__file__).resolve().parents[2]
UI_DIR = ROOT / "src" / "deal_prep" / "ui"
APP_PATH = UI_DIR / "app.py"
TIMEOUT = 60

SECRET_VARS = ("OPENAI_API_KEY", "TAVILY_API_KEY", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY",
               "SUPABASE_SECRET_KEY", "APP_ACCESS_KEY")
SECTION_TITLES = ["1. Executive Summary", "2. Internal Positioning & Pricing",
                  "3. Recent News Signals", "4. Objection Handling",
                  "5. Recommended Talking Points", "6. Knowledge Gaps"]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in SECRET_VARS:
        monkeypatch.delenv(name, raising=False)


def _app() -> AppTest:
    at = AppTest.from_file(str(APP_PATH), default_timeout=TIMEOUT)
    return at.run()


def _submit(at: AppTest, company: str = "Acme Corp", *, mock: bool = True,
            skip_web: bool = False, competitor: str = "RivalCo", **extra) -> AppTest:
    at.text_input(key="company_name").set_value(company)
    at.text_input(key="competitor").set_value(competitor)
    if "industry" in extra:
        at.text_input(key="industry").set_value(extra["industry"])
    if "context" in extra:
        at.text_area(key="context").set_value(extra["context"])
    if "mode" in extra:
        at.radio(key="mode").set_value(extra["mode"])
    if "trace" in extra:
        at.toggle(key="include_trace").set_value(extra["trace"])
    at.toggle(key="mock").set_value(mock)
    at.toggle(key="skip_web").set_value(skip_web)
    _button(at, "Generate brief").click()
    return at.run()


def _button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def _subheaders(at: AppTest) -> list[str]:
    return [s.value for s in at.subheader]


def _all_text(at: AppTest) -> str:
    parts = [e.value for kind in ("markdown", "caption", "error", "warning", "info", "success",
                                  "title", "subheader", "code")
             for e in getattr(at, kind)]
    return "\n".join(str(p) for p in parts)


# ----------------------------------------------------------------------------- access gate


def test_passcode_compare_is_exact():
    assert check_passcode("s3cret-key", "s3cret-key")
    assert not check_passcode("s3cret-ke", "s3cret-key")
    assert not check_passcode("", "s3cret-key")
    assert not check_passcode("S3CRET-KEY", "s3cret-key")


def test_gate_bypassed_when_access_key_unset():
    at = _app()
    assert not at.exception
    assert at.text_input(key="company_name") is not None
    assert not [t for t in at.text_input if t.key == "access_key_input"]


def test_gate_blocks_when_access_key_set(monkeypatch):
    monkeypatch.setenv("APP_ACCESS_KEY", "open-sesame-123")
    at = _app()
    assert not at.exception
    keys = [t.key for t in at.text_input]
    assert keys == ["access_key_input"]  # brief form is not rendered
    assert "Generate brief" not in [b.label for b in at.button]
    assert "open-sesame-123" not in _all_text(at)


def test_gate_rejects_wrong_key(monkeypatch):
    monkeypatch.setenv("APP_ACCESS_KEY", "open-sesame-123")
    at = _app()
    at.text_input(key="access_key_input").set_value("wrong-key")
    _button(at, "Unlock").click()
    at.run()
    assert not at.exception
    assert any("Incorrect access key" in e.value for e in at.error)
    assert [t.key for t in at.text_input] == ["access_key_input"]
    assert "deal_prep_authenticated" not in at.session_state


def test_gate_unlocks_with_exact_key(monkeypatch):
    monkeypatch.setenv("APP_ACCESS_KEY", "open-sesame-123")
    at = _app()
    at.text_input(key="access_key_input").set_value("open-sesame-123")
    _button(at, "Unlock").click()
    at.run()
    assert not at.exception
    assert at.session_state["deal_prep_authenticated"] is True
    assert "company_name" in [t.key for t in at.text_input]
    assert not at.error


# ----------------------------------------------------------------------------- brief flow


def test_initial_page_renders_form_with_input_bounds():
    at = _app()
    assert at.text_input(key="company_name").max_chars == 100
    assert at.text_input(key="competitor").max_chars == 80
    assert at.text_input(key="industry").max_chars == 80
    assert at.text_area(key="context").max_chars == 300
    assert any("never sent to web search" in c.value for c in at.caption)
    assert at.slider(key="news_days").value == 2
    assert at.radio(key="mode").options == ["Executive", "Technical"]
    assert "brief_result" not in at.session_state


def test_mock_mode_end_to_end_renders_all_sections():
    at = _submit(_app())
    assert not at.exception
    assert not at.error

    headers = _subheaders(at)
    for title in SECTION_TITLES:
        assert title in headers
    assert any("Strategic Brief: Acme Corp" in t.value for t in at.title)

    result = at.session_state["brief_result"]
    assert result.request.company_name == "Acme Corp"
    assert result.telemetry.estimated_cost_usd == 0.0  # mock models are priced at $0

    metrics = {m.label: m.value for m in at.metric}
    assert result.web.status in metrics["Web news"]
    assert metrics["Est. cost"] == "$0.0000"
    assert metrics["Total latency"].endswith(" s")
    assert "Tokens" in metrics

    exports = at.session_state["brief_exports"]
    assert exports["md"].startswith("# Strategic Brief: Acme Corp")
    assert "## Trace" not in exports["md"]
    payload = json.loads(exports["json"])
    assert payload["request"]["company_name"] == "Acme Corp"
    assert "trace" not in payload
    assert [b.label for b in at.get("download_button")] == ["⬇️ Download .md", "⬇️ Download .json"]

    assert [e.label for e in at.expander] == ["Sources, Validation & Trace"]
    assert len(at.dataframe) >= 1


def test_mock_mode_hydrates_citations_in_display():
    at = _submit(_app())
    result = at.session_state["brief_result"]
    body = _all_text(at)
    if result.internal_sources:
        assert "[Internal: " in body
    for r in result.web_sources.values():
        assert r.url.replace("(", "%28").replace(")", "%29") in body
    # Handles are hydrated, never displayed raw in the brief sections.
    brief_md = "\n".join(m.value for m in at.markdown)
    assert "INT-1" not in brief_md and "WEB-1" not in brief_md


def test_trace_toggle_adds_trace_to_exports():
    at = _submit(_app(), trace=True)
    exports = at.session_state["brief_exports"]
    assert "## Trace" in exports["md"]
    assert "trace" in json.loads(exports["json"])


def test_skip_web_shows_skipped_status():
    at = _submit(_app(), skip_web=True)
    assert not at.exception
    result = at.session_state["brief_result"]
    assert result.web.status == "skipped"
    assert any("skipped" in m.value for m in at.metric if m.label == "Web news")
    assert any("Web search skipped" in i.value for i in at.info)


def test_tech_mode_uses_tech_section_titles():
    at = _submit(_app(), mode="tech")
    assert at.session_state["brief_result"].request.mode == "tech"
    assert "6. Knowledge Gaps & Open Technical Questions" in _subheaders(at)


def test_private_context_never_reaches_web_query():
    secret = "ZETA-PRIVATE-DEAL-77"
    at = _submit(_app(), context=f"Renewal risk {secret}", industry="Fintech")
    result = at.session_state["brief_result"]
    assert result.request.context and secret in result.request.context
    assert secret not in result.web.query


def test_empty_company_name_shows_clean_error():
    at = _submit(_app(), company="   ")
    assert not at.exception
    assert [e.value for e in at.error] == ["Company name is required."]
    assert "brief_result" not in at.session_state
    assert not at.get("download_button")


def test_missing_live_config_shows_names_only():
    at = _submit(_app(), mock=False)
    assert not at.exception
    errors = [e.value for e in at.error]
    assert len(errors) == 1
    assert errors[0].startswith("Configuration error:")
    assert "SUPABASE_PUBLISHABLE_KEY" in errors[0]
    assert "SUPABASE_SECRET_KEY" not in errors[0]


def test_runtime_error_is_caught_without_leaking_details(monkeypatch):
    def boom(self, request):
        raise RuntimeError("upstream failure token=sk-live-SUPERSECRET at /srv/app")

    monkeypatch.setattr(BriefOrchestrator, "run", boom)
    at = _submit(_app())
    assert not at.exception
    errors = [e.value for e in at.error]
    assert len(errors) == 1
    assert "Something went wrong" in errors[0]
    page = _all_text(at)
    assert "SUPERSECRET" not in page and "Traceback" not in page and "/srv/app" not in page


def test_value_error_is_caught_cleanly(monkeypatch):
    def bad(self, request):
        raise ValueError("Embedding provider returned 0 vectors")

    monkeypatch.setattr(BriefOrchestrator, "run", bad)
    at = _submit(_app())
    assert not at.exception
    assert any("could not be generated" in e.value for e in at.error)


def test_secret_key_is_never_needed_or_read(monkeypatch):
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "should-never-be-used-xyz")
    at = _submit(_app())
    assert not at.exception
    assert "should-never-be-used-xyz" not in _all_text(at)
    assert "should-never-be-used-xyz" not in at.session_state["brief_exports"]["md"]


# ----------------------------------------------------------------------------- static boundaries

FORBIDDEN_IMPORTS = ("openai", "tavily", "supabase", "deal_prep.ingestion",
                     "deal_prep.providers.openai_llm", "deal_prep.providers.openai_embed",
                     "deal_prep.providers.supabase_store", "deal_prep.providers.tavily_search")
ALLOWED_DEAL_PREP = ("deal_prep.config", "deal_prep.models", "deal_prep.providers.factory",
                     "deal_prep.core.orchestrator", "deal_prep.core.renderer", "deal_prep.ui")


def _ui_files() -> list[Path]:
    files = sorted(UI_DIR.glob("*.py"))
    assert {f.name for f in files} >= {"__init__.py", "auth.py", "app.py"}
    return files


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mods: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.append(node.module)
    return mods


@pytest.mark.parametrize("path", _ui_files(), ids=lambda p: p.name)
def test_ui_never_imports_vendor_sdks_or_ingestion(path):
    for mod in _imported_modules(path):
        for forbidden in FORBIDDEN_IMPORTS:
            assert mod != forbidden and not mod.startswith(forbidden + "."), f"{path.name}: {mod}"
        if mod.startswith("deal_prep"):
            assert mod.startswith(ALLOWED_DEAL_PREP), f"{path.name} imports {mod}"


@pytest.mark.parametrize("path", _ui_files(), ids=lambda p: p.name)
def test_ui_never_uses_unsafe_html_or_secret_key(path):
    source = path.read_text(encoding="utf-8")
    assert "unsafe_allow_html" not in source
    assert "st.html" not in source and "components.html" not in source
    assert "SUPABASE_SECRET_KEY" not in source and "supabase_secret_key" not in source
    assert "load_ingest_config" not in source and "build_ingest_providers" not in source
    assert "outputs/" not in source
    assert ".write_text(" not in source and "open(" not in source


def test_auth_uses_constant_time_compare():
    source = (UI_DIR / "auth.py").read_text(encoding="utf-8")
    assert "hmac.compare_digest" in source
