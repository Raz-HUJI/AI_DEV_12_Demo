# Deal-Prep Copilot

A Python CLI that writes a 1-page B2B meeting brief. It combines your internal Markdown docs (RAG over Supabase `pgvector`) with recent web news (Tavily: the last 48h, or the last 30 days if that finds nothing). Every claim cites a source, and the citations are added by deterministic code, never written by the LLM.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # then fill in the keys below
```

| Variable | Used by | Notes |
|---|---|---|
| `OPENAI_API_KEY` | `ingest`, `brief` | Embeddings + synthesis |
| `TAVILY_API_KEY` | `brief` | Not needed with `--no-web` |
| `SUPABASE_URL` | `ingest`, `brief` | `https://<ref>.supabase.co` (a trailing `/rest/v1/` is accepted) |
| `SUPABASE_SECRET_KEY` | `ingest` only | Write key. Never used by `brief`. |
| `SUPABASE_PUBLISHABLE_KEY` | `brief` only | Read-only; RLS allows `SELECT` only |
| `LLM_PROVIDER` / `OPENAI_MODEL` | `brief` | Default `openai` / `gpt-6.2-sol` |
| `EMBEDDING_PROVIDER` / `EMBEDDING_MODEL` | both | Default `openai` / `text-embedding-3-small` (1536 dims) |
| `SEARCH_PROVIDER` / `TAVILY_EXCLUDE_DOMAINS` | `brief` | Default `tavily`; optional comma-separated domain blocklist |

`.env` is loaded from the current working directory, so run commands from the project root.

**Supabase (one time):** paste `sql/setup_supabase.sql` into the Supabase SQL Editor and run it. It creates the `documents` table, the HNSW cosine index, the read-only RLS policy and the `match_documents` RPC.

## Usage

```bash
# Ingest data/docs/*.md (doc type detected from each file's title line)
python -m deal_prep ingest data/docs --dry-run     # parse + chunk only, no keys, no writes
python -m deal_prep ingest data/docs               # per-file replace
python -m deal_prep ingest data/docs --rebuild     # clear the table, re-ingest everything

# Generate a brief (stdout + outputs/{slug}_{YYYY-MM-DD}.md; date is UTC)
python -m deal_prep brief "Snowflake" --context "Competing against CloudNova; CFO focused on cost" --trace
python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --industry "Retail" --mode tech --format json
python -m deal_prep brief "Acme Corp" --no-web             # internal sources only
python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --mock --trace   # offline, $0
```

Brief flags: `--competitor`, `--industry`, `--context` (≤300 chars), `--mode exec|tech`, `--news-days N` (1–30, default 2), `--format md|json`, `--output PATH`, `--no-web`, `--mock`, `--trace`. Progress and a one-line latency/token/cost summary go to stderr.

> **What leaves your machine:** the web query contains only the company name plus `--competitor`/`--industry`, which are treated as public. Put anything private, including internal-only competitor code names, in `--context`; it is used only for internal retrieval. An unknown competitor name in `--competitor` also dilutes the news search.

## Tests

```bash
pytest tests/unit -v                 # offline, never reads .env, $0
pytest tests/live -m live -v         # real OpenAI/Supabase/Tavily (~$0.03); run ingest --rebuild first
```

The live suite checks that `match_documents` returns the expected docs above the 0.45 threshold and returns nothing for an off-topic query. It also checks that the publishable key cannot write, and that one end-to-end brief produces hydrated `INT-*`/`WEB-*` citations saved under `outputs/`.

## Swapping providers

`core/orchestrator.py` and `ingestion/pipeline.py` depend only on the Protocols in `providers/interfaces.py`. To add a vendor (for example, Anthropic for the LLM or Brave for search):

1. Write an adapter in `src/deal_prep/providers/` that satisfies `LLMProvider`, `EmbeddingProvider`, `WebSearchProvider` or `VectorStore`.
2. Add a branch in `providers/factory.py` (`make_llm` / `make_embedder` / `make_search`).
3. Register its required env vars in `config._provider_keys`.
4. Set `LLM_PROVIDER=...` (or `EMBEDDING_PROVIDER` / `SEARCH_PROVIDER`) in `.env`.

If you change the embedding model's dimension, update `vector(1536)` in the SQL and re-run `ingest --rebuild`.
