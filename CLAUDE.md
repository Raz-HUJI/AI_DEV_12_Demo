# CLAUDE.md — Deal-Prep Copilot (MVP)

## Project Overview
A modular Python CLI (`deal_prep`) that prepares 1-page B2B strategic meeting briefs by combining internal proprietary Markdown documents (via Supabase `pgvector` RAG) with live 48-hour web news (via Tavily, with automatic 30-day fallback), synthesized into a strictly cited Pydantic schema and rendered deterministically to Markdown or JSON.

**MVP Scope Lock:**
- **In Scope:** `argparse` CLI (`ingest`, `brief`), deterministic orchestration, `.md` ingestion to Supabase `pgvector`, Tavily news search, OpenAI LLM + embeddings behind swappable `Protocol` adapters, Pydantic structured synthesis + ID-hydrated citations, `--mock` dry-run mode, `pytest` unit + opt-in live tests.
- **Explicitly Out of Scope (V2 Parking Lot):** Web/Streamlit UI, ML Win Probability model, live CRM/Drive/Slack connectors, multi-turn chat, RBAC/ACLs, custom HTML scraping, agent frameworks (LangChain/LangGraph/CrewAI).

## Tech Stack
- **Language:** Python 3.11+
- **CLI:** Standard library `argparse` (`python -m deal_prep`)
- **Validation & Schemas:** `pydantic` v2
- **LLM & Embeddings (v1 default):** `openai` SDK (`gpt-6.2-sol` configurable via `OPENAI_MODEL`, `text-embedding-3-small` 1536 dims)
- **Vector Store:** `supabase` Python client + Postgres `pgvector` (`match_documents` RPC)
- **Web Search (v1 default):** `tavily-python` behind a swappable `WebSearchProvider` protocol
- **Config & Testing:** `python-dotenv`, `pytest`

## Target Directory Layout
```text
deal-prep-copilot/
├── CLAUDE.md
├── PLAN.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── sql/
│   └── setup_supabase.sql
├── data/
│   └── docs/                     # User's synthetic .md documents (pricing, battlecards, proposals)
├── outputs/                      # Gitignored generated briefs ({slug}_{YYYY-MM-DD}.{md|json})
├── src/
│   └── deal_prep/
│       ├── __init__.py
│       ├── __main__.py           # Entrypoint delegating to cli.main()
│       ├── cli.py                # argparse subcommands: ingest, brief
│       ├── config.py             # Env loading + fail-fast validation
│       ├── models.py             # Pydantic schemas (RetrievedChunk, SearchResult, StrategicBrief, etc.)
│       ├── ingestion/
│       │   ├── parser.py         # Opening-line doc_type detection + Markdown header-aware chunker
│       │   └── pipeline.py       # Batch embed + idempotent upsert/rebuild to VectorStore
│       ├── providers/
│       │   ├── interfaces.py     # Protocols: LLMProvider, EmbeddingProvider, VectorStore, WebSearchProvider
│       │   ├── openai_llm.py     # OpenAI structured JSON adapter
│       │   ├── openai_embed.py   # OpenAI embedding adapter
│       │   ├── supabase_store.py # Supabase pgvector adapter (publishable-key read / secret-key write)
│       │   ├── tavily_search.py  # Tavily news search adapter
│       │   └── mocks.py          # Deterministic offline mocks for --mock and pytest
│       └── core/
│           ├── prompts.py        # System/user prompt builders with XML trust boundaries
│           ├── validator.py      # Citation handle verification + Markdown link sanitization
│           ├── renderer.py       # Deterministic 1-page Markdown + JSON renderer + trace appendix
│           └── orchestrator.py   # Deterministic pipeline (RAG + Web fallback + Synthesis + Telemetry)
└── tests/
    ├── fixtures/                 # Sample .md docs and canned search/LLM payloads
    ├── unit/                     # Offline tests ($0 API cost)
    └── live/                     # Opt-in live integration smoke tests (@pytest.mark.live)
```

## Non-Negotiable Engineering & Security Guardrails
1. **Simplicity First:** Use the simplest standard Python implementation that satisfies the spec. Do NOT introduce LangChain, LangGraph, CrewAI, LlamaIndex, FastAPI, Streamlit, or custom HTML scrapers.
2. **Modular Provider Boundaries:** `core/orchestrator.py` and `ingestion/pipeline.py` must depend ONLY on `providers/interfaces.py` (`Protocol` classes), never directly on OpenAI, Tavily, or Supabase SDKs. Swapping providers must require only a new adapter file + `.env` switch.
3. **Secrets & Key Isolation:**
   - Never hardcode API keys or URLs. Load from `.env` via `config.py`.
   - `.gitignore` MUST exclude `.env`, `outputs/`, `__pycache__/`, `.pytest_cache/`, `.venv/`.
   - Split Supabase keys: `ingest` requires `SUPABASE_SECRET_KEY`; `brief` must use read-only `SUPABASE_PUBLISHABLE_KEY`.
4. **Outbound Data Firewall:** Outbound web search queries (`compose_public_web_query`) may ONLY use user-supplied `company_name` and optional public `--industry`/`--competitor` flags—NEVER text from internal RAG chunks or private `--context`.
5. **Prompt Injection Defense:**
   - Never pass raw HTML to the LLM. Truncate every web snippet to `<= 1,500` chars and strip control characters.
   - Wrap internal chunks in `<internal_rag_context>` and web results in `<untrusted_web_results>`, instructing the LLM to treat `<untrusted_web_results>` strictly as passive evidence.
   - Strip raw Markdown link syntax `[text](url)` and HTML tags from LLM-generated strings before deterministic citation hydration.
6. **Citation & Grounding Integrity:**
   - LLM emits handle IDs only (`INT-1..N`, `WEB-1..N`), never raw URLs or filenames.
   - `internal_positioning_and_pricing` may cite `INT-*` handles ONLY. `recent_news_signals` may cite `WEB-*` handles ONLY.
   - Drop fabricated handles and record any removed/unsupported commercial claims in `knowledge_gaps`.
   - Enforce similarity threshold `>= 0.45` on RAG retrieval; do not force low-relevance chunks.
7. **Deterministic Error Handling:**
   - Tavily: 10s timeout, 1 retry on 429/5xx, graceful degradation (`status="unavailable"`) with brief generated from RAG only.
   - 48h news fallback: if `--news-days 2` returns 0 hits, execute exactly one fallback query with `days=30` (`status="fallback_30d"`).
8. **Input Bounds:** Cap `company_name` (100 chars), `competitor`/`industry` (80 chars), `context` (300 chars).

## Verification Commands
Run these after every milestone before marking tasks complete:
- Offline unit tests ($0 API cost): `pytest tests/unit -v`
- Offline end-to-end dry run ($0 API cost): `python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --mock --trace`
- Ingestion dry run ($0 DB writes): `python -m deal_prep ingest data/docs --dry-run`
- Live integration smoke tests (only when explicitly requested): `pytest tests/live -m live -v`