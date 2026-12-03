# PLAN.md — Deal-Prep Copilot Implementation Roadmap

Execute one phase per Claude Code session. Run `/clear` between phases. Do not start the next phase until all verification checks in the current phase pass.

---

## Completed MVP Phases (CLI Core — Phases 1–5)
- [x] **Phase 1:** Project scaffolding, schemas (`models.py`), config profiles (`config.py`), provider `Protocol` interfaces, and `sql/setup_supabase.sql`.
- [x] **Phase 2:** Markdown ingestion (`ingestion/parser.py`, `ingestion/pipeline.py`) with opening-line `doc_type` detection, header-aware chunking, and deterministic chunk IDs.
- [x] **Phase 3:** Core prompts, citation validator, deterministic renderer (`render()`), `BriefOrchestrator`, and offline mock providers.
- [x] **Phase 4:** OpenAI, Supabase (`SUPABASE_PUBLISHABLE_KEY` read / `SUPABASE_SECRET_KEY` write), and Tavily adapters, `providers/factory.py`, and `argparse` CLI (`ingest`, `brief`).
- [x] **Phase 5:** Live integration smoke tests (`tests/live/test_live_smoke.py`), NexaStream corpus ingestion, and initial `README.md`.

---

## Phase 6: Thin Streamlit Web UI, Access Gate & Offline `AppTest` Suite
**Goal:** Build a clean, brief-only Streamlit web interface over the existing `BriefOrchestrator` and `render()` pipeline, protected by an optional `APP_ACCESS_KEY` passcode gate, and verified offline with Streamlit's `AppTest` at $0 API cost.

**Target Files:**
- `pyproject.toml` (add `streamlit` dependency)
- `.gitignore` (add `.streamlit/secrets.toml`)
- `.env.example` (add optional `APP_ACCESS_KEY=`)
- `src/deal_prep/config.py` (add `get_app_access_key()` helper if needed; keep existing loaders intact)
- `src/deal_prep/ui/__init__.py`
- `src/deal_prep/ui/auth.py`
- `src/deal_prep/ui/app.py`
- `tests/unit/test_ui.py`

**Tasks:**
- [x] Add `streamlit` to `pyproject.toml`, ensure `.gitignore` ignores `.streamlit/secrets.toml`, and document optional `APP_ACCESS_KEY=` in `.env.example`.
- [x] Implement `src/deal_prep/ui/auth.py`:
  - Read `APP_ACCESS_KEY` from environment.
  - If unset/empty, return authenticated immediately (zero friction locally).
  - If set, render a clean password input form, verify with `hmac.compare_digest`, store authenticated state in `st.session_state`, and block the rest of the page until unlocked.
- [x] Implement `src/deal_prep/ui/app.py` (thin view layer; standard Streamlit widgets only; zero `unsafe_allow_html=True`; zero direct SDK or ingestion imports):
  - **Sidebar Form:**
    - `Company Name` (required, `max_chars=100`), `Competitor` (`max_chars=80`, placeholder e.g. `CloudNova, DataSphere`), `Industry` (`max_chars=80`).
    - `Private Context` (`text_area`, `max_chars=300`) with explicit caption: *"Internal RAG only — never sent to web search."*
    - `Mode` (`exec` / `tech`), `News Window (days)` (`1–30`, default `2`), `Skip Web Search` toggle, `Mock Mode ($0 offline)` toggle, `Include Trace in Exports` toggle.
    - Submit button running `BriefOrchestrator` via `providers/factory.py` inside `st.spinner(...)`, caching the latest `BriefResult` in `st.session_state`.
  - **Main Output Panel:**
    - Top status strip: web freshness status badge (`ok`, `fallback_30d`, `empty`, `unavailable`, `skipped`) with clear warning/info callout on fallback or outage + telemetry metrics (total latency, tokens, estimated USD cost).
    - Canonical brief display covering all 6 sections (Executive Summary, Internal Positioning & Pricing, Recent News Signals, Objection Handling, Recommended Talking Points, and a visually distinct **Knowledge Gaps** callout) with hydrated citations/links.
    - In-memory export buttons (`st.download_button`) for `.md` and `.json` built via `core/renderer.py:render()` (no writes to local `outputs/`).
    - Collapsible `st.expander("Sources, Validation & Trace")` showing `internal_sources` (file, `doc_type`, section, similarity score), `web_sources` (title, domain, date, URL), `rag_query`, per-step latencies, and any removed/flagged items from `ValidationReport`.
  - **Safe Error Boundary:** Catch `ValueError` / config / runtime errors cleanly and display user-friendly `st.error(...)` messages without leaking stack traces or keys.
- [x] Write `tests/unit/test_ui.py` using `streamlit.testing.v1.AppTest`:
  - Verify access gate blocks when `APP_ACCESS_KEY` is set, rejects wrong key, and unlocks with exact key.
  - Verify access gate is bypassed when `APP_ACCESS_KEY` is unset.
  - Verify end-to-end Mock Mode run renders all sections, web status, telemetry, and download data with $0 API cost.
  - Verify empty company name shows a clean validation error without crashing.
  - Add static import boundary test verifying `src/deal_prep/ui/` never imports `openai`, `tavily`, `supabase`, or `deal_prep.ingestion`, and never uses `unsafe_allow_html=True`.

**Definition of Done:**
- `pip install -e ".[dev]"` succeeds cleanly.
- `pytest tests/unit -v` (including `tests/unit/test_ui.py`) passes 100% with zero network calls.
- Local smoke check `streamlit run src/deal_prep/ui/app.py` starts cleanly without errors.

---

## Phase 7: Railway Deployment Packaging & Final Documentation
**Goal:** Package the Streamlit UI for reliable, secure one-click deployment on Railway using Docker, a native Streamlit healthcheck, and clear operational documentation.

**Target Files:**
- `.streamlit/config.toml`
- `Dockerfile`
- `.dockerignore`
- `railway.json`
- `tests/unit/test_deploy_config.py`
- `README.md`

**Tasks:**
- [x] Create `.streamlit/config.toml` with safe production defaults (`headless = true`, `gatherUsageStats = false`, `enableXsrfProtection = true`).
- [x] Create `.dockerignore` excluding `.git`, `.env`, `.env.*`, `.streamlit/secrets.toml`, `outputs/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `tests/`, `data/` (confirming no local secrets or synthetic source files are baked unnecessarily into the web image).
- [x] Create a minimal, non-root `Dockerfile`:
  - Base `python:3.11-slim`, install package via `pip install --no-cache-dir .` (using `pyproject.toml` + `src/`).
  - Switch to a non-root user.
  - `CMD` launches `streamlit run src/deal_prep/ui/app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true` (shell form so Railway's `$PORT` expands at runtime).
- [x] Create `railway.json` specifying the Dockerfile builder, `healthcheckPath: "/_stcore/health"`, `healthcheckTimeout: 100`, and `restartPolicyType: "ON_FAILURE"`.
- [x] Write `tests/unit/test_deploy_config.py` verifying:
  - `railway.json` is valid JSON with `/_stcore/health` configured.
  - `.dockerignore` and `.gitignore` exclude `.env`, `.streamlit/secrets.toml`, and `outputs/`.
  - `Dockerfile` binds `0.0.0.0`, expands `PORT`, uses non-root user, and references `src/deal_prep/ui/app.py`.
- [x] Update `README.md` with:
  - Running the Streamlit UI locally (`streamlit run src/deal_prep/ui/app.py`).
  - Step-by-step Railway deployment instructions.
  - Explicit environment variable table separating **Railway Web Service Variables** (`OPENAI_API_KEY`, `TAVILY_API_KEY`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `APP_ACCESS_KEY` — explicitly noting **do NOT add `SUPABASE_SECRET_KEY`**) from **Local Admin Ingest Variables** (`SUPABASE_SECRET_KEY`).

**Definition of Done:**
- `pytest tests/unit -v` passes 100%.
- All CLI checks (`--mock --trace` and `ingest --dry-run`) still pass with zero regressions.
- (Optional if Docker is installed locally) `docker build -t deal-prep-copilot .` builds cleanly.