# PLAN.md — Deal-Prep Copilot Implementation Roadmap

Execute one phase per Claude Code session. Run `/clear` between phases. Do not start the next phase until all verification checks in the current phase pass.

---

## Pre-Flight Manual Step (User — 3 Minutes, Before Phase 5)
1. Place your synthetic `.md` files inside `data/docs/`.
2. Copy `.env.example` → `.env` and fill in `OPENAI_API_KEY`, `TAVILY_API_KEY`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`.
3. Once Phase 1 creates `sql/setup_supabase.sql`, paste and execute it once in the Supabase SQL Editor.

---

## Phase 1: Project Scaffolding, Schemas, Protocols & SQL Spec
**Goal:** Establish the package skeleton, configuration validation, Pydantic schemas, provider `Protocol` interfaces, and Supabase SQL migration.

**Target Files:**
- `pyproject.toml`, `.gitignore`, `.env.example`
- `sql/setup_supabase.sql`
- `src/deal_prep/__init__.py`, `src/deal_prep/__main__.py`, `src/deal_prep/config.py`, `src/deal_prep/models.py`
- `src/deal_prep/providers/__init__.py`, `src/deal_prep/providers/interfaces.py`
- `tests/unit/test_models_and_config.py`

**Tasks:**
- [x] Initialize `pyproject.toml` with package layout (`src/deal_prep`), dependencies (`openai`, `supabase`, `tavily-python`, `pydantic`, `python-dotenv`), dev dependency (`pytest`), and pytest marker `live`.
- [x] Create `.gitignore` (excluding `.env`, `outputs/`, caches, venvs) and `.env.example` documenting all required/optional vars (`LLM_PROVIDER=openai`, `OPENAI_MODEL=gpt-6.2-sol`, `EMBEDDING_PROVIDER=openai`, `EMBEDDING_MODEL=text-embedding-3-small`, `SEARCH_PROVIDER=tavily`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY`).
- [x] Write `sql/setup_supabase.sql`: enable `vector` extension, create `documents` table (`id TEXT PRIMARY KEY`, `source_file`, `doc_type`, `section_header`, `content`, `metadata JSONB`, `embedding VECTOR(1536)`, `ingested_at`), create HNSW/IVFFlat cosine index, enable RLS with read-only `SELECT` policy for the `anon` role (used by the publishable key), and create `match_documents(query_embedding, match_threshold, match_count, filter_doc_type)` RPC.
- [x] Implement `config.py` with separate validation profiles (`load_ingest_config()` requiring `SUPABASE_SECRET_KEY`; `load_brief_config(mock=False)` requiring `SUPABASE_PUBLISHABLE_KEY`, skipping external keys when `mock=True`).
- [x] Implement `models.py`: `BriefRequest` (with input length caps + control-char stripping), `DocumentChunk`, `RetrievedChunk`, `SearchResult` (snippet `<= 1,500` chars), `WebSearchBundle`, `CitedPoint`, `ObjectionCounter`, `StrategicBrief`, `RunTelemetry`.
- [x] Define `Protocol` interfaces in `providers/interfaces.py`: `EmbeddingProvider`, `LLMProvider`, `VectorStore`, `WebSearchProvider`.
- [x] Write unit tests validating input bounds, config fail-fast behavior, and schema constraints.

**Definition of Done:**
- `pip install -e ".[dev]"` succeeds cleanly.
- `pytest tests/unit/test_models_and_config.py -v` passes 100%.

---

## Phase 2: Markdown Ingestion, Opening-Line Type Detection & Chunking
**Goal:** Parse the user's actual synthetic `.md` files cleanly (respecting their opening-line file-type wording), split by Markdown headers, and wire up the ingestion pipeline against the `VectorStore` protocol.

**Target Files:**
- `src/deal_prep/ingestion/__init__.py`
- `src/deal_prep/ingestion/parser.py`
- `src/deal_prep/ingestion/pipeline.py`
- `tests/fixtures/` (sample `.md` test fixtures mirroring real doc headers)
- `tests/unit/test_ingestion.py`

**Tasks:**
- [x] **Inspect `data/docs/*.md` first** (read the opening ~10 lines of existing files if present) to align `doc_type` detection with the exact wording used at the top of the user's files (`pricing`, `battlecard`, `proposal`, `general`), with optional YAML frontmatter and filename fallback.
- [x] Implement header-aware Markdown chunker (`H1`/`H2`/`H3` breadcrumb tracking, ~400–600 token target chunks, ~10% overlap for long sections, preserving Markdown tables intact where possible).
- [x] Prefix every chunk's `content` with `[Doc: <source_file> | Type: <doc_type> | Section: <section_header>]` and compute deterministic `id = sha256(source_file + "::" + str(chunk_index))`.
- [x] Implement `ingestion/pipeline.py` supporting `--dry-run` (prints file/doc_type/chunk summary without embedding or DB calls), per-file replace, and `--rebuild` (clear + full re-ingest).
- [x] Write unit tests covering opening-line type detection, section breadcrumbs, deterministic IDs, dry-run mode, and mock ingestion.

**Definition of Done:**
- `pytest tests/unit/test_ingestion.py -v` passes 100%.
- If `data/docs/` has files, parser correctly classifies every file's `doc_type` (verified in output).

---

## Phase 3: Prompts, Citation Validator, Renderer & Deterministic Orchestrator (Offline)
**Goal:** Build the entire core brief-generation engine, security guardrails, fallback state machine, deterministic renderer, and mock providers—fully testable at $0 API cost.

**Target Files:**
- `src/deal_prep/core/__init__.py`
- `src/deal_prep/core/prompts.py`
- `src/deal_prep/core/validator.py`
- `src/deal_prep/core/renderer.py`
- `src/deal_prep/core/orchestrator.py`
- `src/deal_prep/providers/mocks.py`
- `tests/unit/test_security_and_validator.py`
- `tests/unit/test_orchestrator_and_renderer.py`

**Tasks:**
- [x] Implement `prompts.py`:
  - `compose_rag_query()` (uses company, competitor, industry, context, mode).
  - `compose_public_web_query()` (strict firewall: company + optional public industry/competitor ONLY).
  - System + user prompt builder wrapping `<internal_rag_context>` and `<untrusted_web_results>`, enforcing `exec` vs `tech` focus and strict handle rules.
- [x] Implement `validator.py`:
  - Strip unknown/fabricated handle IDs.
  - Enforce `INT-*` ONLY on `internal_positioning_and_pricing` (drop/flag non-internal claims into `knowledge_gaps`).
  - Enforce `WEB-*` ONLY on `recent_news_signals`.
  - Strip raw Markdown links `[text](url)` and HTML tags from all LLM text fields.
- [x] Implement `renderer.py`:
  - Deterministically hydrate `INT-*` → `` `[Internal: {source_file} §{section_header}]` `` and `WEB-*` → `[{source_domain}, {published_date}]({url})`.
  - Render the exact 6-section 1-page Markdown template + Provenance footer + optional `--trace` section, plus `--format json`.
- [x] Implement `orchestrator.py`:
  - Deterministic flow: RAG search (`threshold=0.45`, `top_k=8`) + Web search (`days=request.news_days`, 1x fallback to `days=30` when default 2-day search returns 0 hits, graceful `unavailable` on exceptions, `skipped` when `--no-web`).
  - Capture `RunTelemetry` (per-step latency, chunk count, web status, token usage, estimated USD cost).
- [x] Implement `providers/mocks.py` (in-memory mock store, search provider, embeddings, and LLM returning valid `StrategicBrief` payloads).
- [x] Write thorough unit tests covering: outbound query firewall, prompt-injection delimiter wrapping, Markdown link stripping, fabricated-citation rejection, `WEB-*`-in-pricing rejection, all 5 fallback states, `exec`/`tech` rendering, and JSON export.

**Definition of Done:**
- `pytest tests/unit -v` passes 100% with zero network calls.

---

## Phase 4: Real Provider Adapters & `argparse` CLI Wiring
**Goal:** Implement the swappable OpenAI, Supabase, and Tavily adapters, factory routing via `.env`, and the complete `argparse` CLI.

**Target Files:**
- `src/deal_prep/providers/openai_embed.py`
- `src/deal_prep/providers/openai_llm.py`
- `src/deal_prep/providers/supabase_store.py`
- `src/deal_prep/providers/tavily_search.py`
- `src/deal_prep/providers/factory.py`
- `src/deal_prep/cli.py`
- `tests/unit/test_adapters_and_cli.py`

**Tasks:**
- [x] Implement `openai_embed.py` (`text-embedding-3-small`, batched requests) and `openai_llm.py` (structured Pydantic output via OpenAI SDK, capturing prompt/completion token counts).
- [x] Implement `supabase_store.py`: write/delete/rebuild methods using `SUPABASE_SECRET_KEY`; read-only `search()` calling `match_documents` RPC via `SUPABASE_PUBLISHABLE_KEY`.
- [x] Implement `tavily_search.py`: `topic="news"`, `days`, `max_results=5`, 10s timeout, 1 retry on 429/5xx, domain extraction, snippet sanitization + 1,500-char truncation, optional `exclude_domains`.
- [x] Implement `providers/factory.py` reading `LLM_PROVIDER`, `EMBEDDING_PROVIDER`, `SEARCH_PROVIDER` from config (or returning mock providers when `mock=True`).
- [x] Implement `cli.py` with `argparse` subcommands:
  - `ingest <docs_dir> [--rebuild] [--dry-run]`
  - `brief <company_name> [--competitor] [--industry] [--context] [--mode exec|tech] [--news-days 2] [--format md|json] [--output PATH] [--no-web] [--mock] [--trace]`
  - Print brief to `stdout`, save to `./outputs/{slug}_{YYYY-MM-DD}.{ext}` (or `--output`), print progress & 1-line latency/token/cost summary to `stderr`.
  - Clean user-facing error handling (no raw stack traces exposing secrets).
- [x] Write unit tests mocking SDK clients (verifying Tavily retry/timeout, Supabase RPC payload, OpenAI structured call, and CLI argument/file-output behavior).

**Definition of Done:**
- `pytest tests/unit -v` passes 100%.
- `python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --mock --trace` prints a clean 1-page brief, writes `outputs/acme-corp_*.md`, and logs telemetry to `stderr`.
- `python -m deal_prep ingest data/docs --dry-run` runs cleanly without error.

---

## Phase 5: Live Integration Smoke Tests & Handoff Polish
**Goal:** Verify real Supabase ingestion, live Tavily + OpenAI synthesis, and finalize concise usage docs.

**Target Files:**
- `tests/live/test_live_smoke.py`
- `README.md`

**Tasks:**
- [x] Write opt-in `@pytest.mark.live` smoke tests in `tests/live/test_live_smoke.py`:
  - Verify Supabase `match_documents` retrieves expected doc(s) from ingested synthetic `.md` corpus above `0.45`.
  - Verify one end-to-end live brief run produces valid hydrated `INT-*` and `WEB-*` citations and saves output to `outputs/`.
- [x] Run `python -m deal_prep ingest data/docs --rebuild` against live Supabase (after user confirms `.env` and SQL setup are ready).
- [x] Run `pytest tests/live -m live -v` and one live CLI test (`python -m deal_prep brief "<Target Company>" --trace`) and fix any edge cases found.
- [x] Write a concise `README.md` covering setup, `.env` keys, Supabase SQL step, `ingest` / `brief` CLI examples, and how to swap LLM/search providers via `providers/factory.py`.

**Definition of Done:**
- `pytest tests/unit -v` passes 100%.
- `pytest tests/live -m live -v` passes 100%.
- Live CLI run produces an accurate, strictly cited 1-page brief saved in `outputs/` with accurate provenance and cost telemetry.
