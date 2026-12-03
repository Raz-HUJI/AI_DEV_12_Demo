# Deal-Prep Copilot — Project Overview (context for UI work)

## What it is
Deal-Prep Copilot turns a company name into a **1-page strategic meeting brief** for a B2B sales rep. It combines two sources of evidence:
- **Internal knowledge**: the seller's private Markdown docs (pricing, battlecards, case studies, playbooks, product specs), stored in Supabase `pgvector`.
- **Live web news**: the last 48 hours of news about the target company, from Tavily, falling back to 30 days if nothing turns up.

An LLM (OpenAI by default) combines both into a strict Pydantic schema. Every claim points to a source handle (`INT-n` / `WEB-n`), and the code, not the LLM, turns those handles into real citations.

All five phases of `PLAN.md` are done. The MVP is a working **`argparse` CLI** (`python -m deal_prep`) with no UI. A web UI was explicitly left out of the MVP and parked for V2. That is the gap the UI work fills.

## How it works (pipeline)
1. **Ingest** (`deal_prep ingest data/docs [--rebuild] [--dry-run]`): each `.md` file is classified by `doc_type` (pricing, battlecard, proposal, case_study, playbook, product_spec, general) and split into chunks by header, each with a breadcrumb like `[Doc | Type | Section]`. The chunks are embedded (`text-embedding-3-small`, 1536-d) and upserted with deterministic IDs. Writing requires `SUPABASE_SECRET_KEY`.
2. **Brief** (`deal_prep brief "<Company>" [--competitor] [--industry] [--context] [--mode exec|tech] [--news-days N] [--no-web] [--mock] [--trace] [--format md|json]`). `BriefOrchestrator.run(BriefRequest)` runs these steps in a fixed order:
   - **RAG**: embeds a query built from company, competitor, industry, context and mode, then calls the `match_documents` RPC (similarity ≥ 0.45, top 8). This step uses the read-only `SUPABASE_PUBLISHABLE_KEY`.
   - **Web**: runs a Tavily news search built **only** from the public fields (company, competitor, industry). The private `--context` never leaves the system. The search reports one of 5 states: `ok`, `fallback_30d`, `empty`, `unavailable` (any error; the brief still generates from RAG alone), or `skipped` (`--no-web`).
   - **Synthesis**: the LLM receives internal chunks wrapped in `<internal_rag_context>` and web results wrapped in `<untrusted_web_results>`, and returns a `StrategicBrief`.
   - **Validation**: drops fabricated handles. It enforces `INT-*` handles only in the pricing section and `WEB-*` handles only in the news section, strips links and HTML, and logs removed claims to `knowledge_gaps`.
   - **Render**: produces deterministic Markdown or JSON, with an optional trace section.
3. **Telemetry**: every run records per-step latency (rag, web, synthesis, validation), chunk and result counts, token usage and estimated USD cost.

## Key data contract a UI would consume
`BriefResult` (in `src/deal_prep/models.py`) contains:
- `request`: a `BriefRequest`. Input caps: company 100, competitor 80, industry 80, context 300 characters.
- `brief`: a `StrategicBrief` with these 6 sections:
  1. Executive Summary
  2. Internal Positioning & Pricing (`INT` handles only)
  3. Recent News Signals (`WEB` handles only)
  4. Objection Handling (objection → counter)
  5. Recommended Talking Points
  6. Knowledge Gaps
- `internal_sources`: maps `INT-n` to a `RetrievedChunk` (file, doc_type, section, similarity, content).
- `web_sources`: maps `WEB-n` to a `SearchResult` (title, url, domain, date, snippet).
- `web`: a `WebSearchBundle` with the status, query, days requested and days used.
- `telemetry` (`RunTelemetry`), `validation` (`ValidationReport`: what the validator removed), `rag_query` and `generated_at`.

`render(result, fmt="md"|"json", trace=bool)` in `core/renderer.py` gives the canonical output. Saved briefs go to `outputs/{slug}_{YYYY-MM-DD}.{md|json}`.

## Constraints any UI must preserve
- Call the existing `BriefOrchestrator`, `render` and `providers/factory.py` (which provides a `mock=True` option). Do not duplicate pipeline logic, and do not import OpenAI, Tavily or Supabase SDKs into UI code.
- The brief flow uses only the publishable key. Ingest and rebuild need the secret key and should be treated as admin actions.
- Show the private `--context` field clearly as internal-only. Show web status and fallback states, citations with their provenance, knowledge gaps, and cost and latency telemetry.
- Keep `--mock` mode, which costs $0 and runs offline, available for demos and tests.
- No agent frameworks (LangChain and similar). Prefer the simplest Python option that fits the stack, such as Streamlit or FastAPI with a light frontend, and note that this choice reverses the MVP's out-of-scope list.

## Current corpus
`data/docs/` holds 15 synthetic docs for a fictional vendor **NexaStream**:
- 4 battlecards (CloudNova, DataSphere, InsightForge, QuantaLake)
- 4 case studies
- 3 pricing docs
- 2 playbooks
- 2 product specs
