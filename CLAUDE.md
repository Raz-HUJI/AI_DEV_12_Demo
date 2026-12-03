# CLAUDE.md — Deal-Prep Copilot

## Project Overview
A modular Python application (`deal_prep`) with both an **`argparse` CLI** (admin ingestion + headless briefs) and a **thin Streamlit web UI** (deployed on Railway) that turns a target company name into a 1-page B2B strategic meeting brief. It combines internal proprietary Markdown documents (via Supabase `pgvector` RAG) with live 48-hour web news (via Tavily, falling back to 30 days), synthesized into a strictly cited Pydantic schema (`BriefResult`) and rendered deterministically to Markdown or JSON.

**Scope Lock:**
- **In Scope:**
  - CLI (`ingest`, `brief`) for admin document indexing and headless runs.
  - Thin Streamlit web UI (`src/deal_prep/ui/app.py`) for **brief generation only**, protected by an optional `APP_ACCESS_KEY` passcode gate.
  - Deterministic orchestration (`BriefOrchestrator`), `.md` ingestion to Supabase `pgvector`, Tavily news search, OpenAI LLM + embeddings behind swappable `Protocol` adapters, Pydantic structured synthesis + ID-hydrated citations, `--mock` / Mock Mode ($0 offline), `pytest` unit + Streamlit `AppTest` + opt-in live tests.
  - Railway deployment packaging (`Dockerfile`, `.dockerignore`, `railway.json`, `.streamlit/config.toml`).
- **Explicitly Out of Scope (Parking Lot):** In-browser document upload/ingestion/rebuild, ML Win Probability model, live CRM/Drive/Slack connectors, multi-turn chat, per-user RBAC/ACLs, custom HTML scraping, agent frameworks (LangChain/LangGraph/CrewAI), FastAPI/React frontends.

## Tech Stack
- **Language:** Python 3.11+
- **CLI:** Standard library `argparse` (`python -m deal_prep`)
- **Web UI:** `streamlit` (standard widgets only; tested offline via `streamlit.testing.v1.AppTest`)
- **Validation & Schemas:** `pydantic` v2
- **LLM & Embeddings (v1 default):** `openai` SDK (`gpt-6.2-sol` configurable via `OPENAI_MODEL`, `text-embedding-3-small` 1536 dims)
- **Vector Store:** `supabase` Python client + Postgres `pgvector` (`match_documents` RPC)
- **Web Search (v1 default):** `tavily-python` behind a swappable `WebSearchProvider` protocol
- **Deployment:** Docker + Railway (`/_stcore/health` healthcheck, `$PORT` binding)
- **Config & Testing:** `python-dotenv`, `pytest`

## Target Directory Layout
```text
deal-prep-copilot/
├── CLAUDE.md
├── PLAN.md
├── PROJECT_OVERVIEW.md
├── README.md
├── pyproject.toml
├── Dockerfile
├── .dockerignore
├── railway.json
├── .env.example
├── .gitignore
├── .streamlit/
│   └── config.toml               # Non-secret Streamlit server settings (never commit secrets.toml)
├── sql/
│   └── setup_supabase.sql
├── data/
│   └── docs/                     # Synthetic .md documents (NexaStream corpus)
├── outputs/                      # Gitignored local CLI briefs ({slug}_{YYYY-MM-DD}.{md|json})
├── src/
│   └── deal_prep/
│       ├── __init__.py
│       ├── __main__.py           # Entrypoint delegating to cli.main()
│       ├── cli.py                # argparse subcommands: ingest, brief
│       ├── config.py             # Env loading + fail-fast validation
│       ├── models.py             # Pydantic schemas (BriefRequest, BriefResult, StrategicBrief, etc.)
│       ├── ingestion/
│       │   ├── parser.py         # Opening-line doc_type detection + Markdown header-aware chunker
│       │   └── pipeline.py       # Batch embed + idempotent upsert/rebuild to VectorStore
│       ├── providers/
│       │   ├── interfaces.py     # Protocols: LLMProvider, EmbeddingProvider, VectorStore, WebSearchProvider
│       │   ├── factory.py        # Provider wiring + mock=True factory
│       │   ├── openai_llm.py     # OpenAI structured JSON adapter
│       │   ├── openai_embed.py   # OpenAI embedding adapter
│       │   ├── supabase_store.py # Supabase pgvector adapter (publishable-key read / secret-key write)
│       │   ├── tavily_search.py  # Tavily news search adapter
│       │   └── mocks.py          # Deterministic offline mocks for --mock and pytest
│       ├── core/
│       │   ├── prompts.py        # System/user prompt builders with XML trust boundaries
│       │   ├── validator.py      # Citation handle verification + Markdown link sanitization
│       │   ├── renderer.py       # Deterministic 1-page Markdown + JSON renderer + trace appendix
│       │   └── orchestrator.py   # Deterministic pipeline (RAG + Web fallback + Synthesis + Telemetry)
│       └── ui/
│           ├── __init__.py
│           ├── auth.py           # Optional APP_ACCESS_KEY passcode gate (constant-time compare)
│           └── app.py            # Thin Streamlit UI calling factory + BriefOrchestrator + render()
└── tests/
    ├── fixtures/                 # Sample .md docs and canned search/LLM payloads
    ├── unit/                     # Offline tests ($0 API cost, includes Streamlit AppTest & deploy checks)
    └── live/                     # Opt-in live integration smoke tests (@pytest.mark.live)
```

## Non-Negotiable Engineering & Security Guardrails
1. **Simplicity First:** Use standard Python and standard Streamlit widgets only. Do NOT introduce LangChain, LangGraph, CrewAI, LlamaIndex, FastAPI, React, custom HTML/CSS/JS hacks, or custom HTML scrapers.
2. **Strict Layer & Provider Boundaries:**
   - `core/orchestrator.py` and `ingestion/pipeline.py` must depend ONLY on `providers/interfaces.py` (`Protocol` classes), never directly on OpenAI, Tavily, or Supabase SDKs.
   - `ui/` must be a thin presentation layer calling ONLY `config.py`, `models.py`, `providers/factory.py`, `core/orchestrator.py`, and `core/renderer.py`. It must NEVER duplicate pipeline logic, NEVER import `openai`/`tavily`/`supabase`, and NEVER import `deal_prep.ingestion`.
3. **Secrets, Key Isolation & Access Gate:**
   - Never hardcode API keys, access keys, or URLs. Load from environment / `.env` via `config.py`.
   - `.gitignore` and `.dockerignore` MUST exclude `.env`, `.streamlit/secrets.toml`, `outputs/`, `__pycache__/`, `.pytest_cache/`, `.venv/`.
   - Split Supabase keys: `ingest` (CLI-only) requires `SUPABASE_SECRET_KEY`; `brief` (CLI + Streamlit UI) MUST use read-only `SUPABASE_PUBLISHABLE_KEY`. Never expose `SUPABASE_SECRET_KEY` to the UI or Railway service.
   - UI Access Gate: When `APP_ACCESS_KEY` is set in the environment, block access until the user enters a matching passcode verified via `hmac.compare_digest`. When unset/empty, bypass cleanly for local development.
4. **Outbound Data Firewall:** Outbound web search queries (`compose_public_web_query`) may ONLY use user-supplied `company_name` and optional public `industry`/`competitor`—NEVER text from internal RAG chunks or private `context`. The UI must label the private context input explicitly as internal-only.
5. **Prompt Injection & XSS Defense:**
   - Never pass raw HTML to the LLM. Truncate every web snippet to `<= 1,500` chars and strip control characters.
   - Wrap internal chunks in `<internal_rag_context>` and web results in `<untrusted_web_results>`, treating web text strictly as passive evidence.
   - Strip raw Markdown link syntax `[text](url)` and HTML tags from LLM strings before citation hydration.
   - In Streamlit (`ui/app.py`), NEVER use `unsafe_allow_html=True` on any user input, RAG chunk, web snippet, or LLM output.
   - Catch runtime exceptions cleanly at the UI boundary so raw tracebacks or environment details never render in the browser.
6. **Citation & Grounding Integrity:**
   - LLM emits handle IDs only (`INT-1..N`, `WEB-1..N`), never raw URLs or filenames.
   - Internal Positioning & Pricing cites `INT-*` ONLY; Recent News Signals cites `WEB-*` ONLY.
   - Drop fabricated handles and log removed claims to `knowledge_gaps` / `ValidationReport`.
   - Enforce similarity threshold `>= 0.45` on RAG retrieval.
7. **Deterministic Error Handling & Ephemeral Filesystem Safety:**
   - Tavily: 10s timeout, 1 retry on 429/5xx, graceful degradation (`status="unavailable"`) with brief generated from RAG only.
   - 48h news fallback: if default 2-day search returns 0 hits, execute one fallback query with `days=30` (`status="fallback_30d"`).
   - UI exports MUST use in-memory `st.download_button` from `render()`—never rely on writing files to ephemeral container disk (`outputs/`) on Railway.
8. **Input Bounds:** Cap `company_name` (100 chars), `competitor`/`industry` (80 chars), `context` (300 chars) in both `BriefRequest` and Streamlit widget `max_chars`.

## Verification Commands
Run these after every milestone before marking tasks complete:
- Offline unit + UI `AppTest` + deploy config tests ($0 API cost): `pytest tests/unit -v`
- Offline CLI end-to-end dry run ($0 API cost): `python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --mock --trace`
- Ingestion dry run ($0 DB writes): `python -m deal_prep ingest data/docs --dry-run`
- Local Streamlit UI launch: `streamlit run src/deal_prep/ui/app.py`
- Live integration smoke tests (only when explicitly requested): `pytest tests/live -m live -v`