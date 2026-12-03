# Deal-Prep Copilot

A Python CLI and a thin Streamlit web UI that write a 1-page B2B meeting brief. It combines your internal Markdown docs (RAG over Supabase `pgvector`) with recent web news (Tavily: the last 48h, or the last 30 days if that finds nothing). Every claim cites a source, and the citations are added by deterministic code, never written by the LLM.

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
| `APP_ACCESS_KEY` | web UI | Optional passcode. Empty = no gate (local dev). |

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

## Web UI (Streamlit)

The web UI generates briefs only. Document ingestion stays in the CLI. It calls the same factory, orchestrator and renderer as `brief`.

```bash
streamlit run src/deal_prep/ui/app.py     # http://localhost:8501
```

- Fill in the sidebar form and click **Generate brief**. Turn on **Mock Mode ($0 offline)** to try it without any keys.
- **Private Context** is used for internal retrieval only and is never sent to web search.
- Use **Download .md** / **Download .json** to export. The files are built in memory, and nothing is written to `outputs/`. Turn on **Include Trace in Exports** to add the trace appendix.
- Expand **Sources, Validation & Trace** to see the retrieved chunks, news sources, queries, step latencies and anything the citation validator removed.
- If `APP_ACCESS_KEY` is set, the page is locked until that exact passcode is entered (constant-time compare). If it's empty, the gate is skipped.

## Deploy to Railway

The repo ships with a `Dockerfile` (Python 3.11 slim, non-root user), a `railway.json` (Dockerfile builder, health check on Streamlit's `/_stcore/health`, restart on failure) and a non-secret `.streamlit/config.toml` (headless, XSRF protection on, usage stats off, error details hidden from the browser). `.dockerignore` keeps `.env`, `.streamlit/secrets.toml`, `outputs/`, `tests/` and `data/` out of the image.

1. **Ingest from your machine first.** The web service is read-only. Run `python -m deal_prep ingest data/docs --rebuild` locally with `SUPABASE_SECRET_KEY` in your local `.env`.
2. **Create the service.** In Railway, choose **New Project → Deploy from GitHub repo** and pick this repository. Railway detects `railway.json` and builds the `Dockerfile`.
3. **Set the variables** listed under *Railway Web Service Variables* below in the service's **Variables** tab.
4. **Deploy.** The container starts `streamlit run src/deal_prep/ui/app.py` on `0.0.0.0:$PORT`. Railway sets `PORT` itself, and the default is 8501 when running locally. The deploy goes live once `/_stcore/health` returns `ok`.
5. **Expose it.** Under **Settings → Networking → Generate Domain**, create a public URL. Then open it and enter your `APP_ACCESS_KEY`.

To test the image locally (optional): `docker build -t deal-prep-copilot . && docker run --rm -p 8501:8501 --env-file .env.web deal-prep-copilot`. Here `.env.web` is a file holding only the web variables below.

### Railway Web Service Variables

| Variable | Required | Notes |
|---|---|---|
| `OPENAI_API_KEY` | yes | Embeddings + synthesis |
| `TAVILY_API_KEY` | yes* | *Not needed if users always choose **Skip Web Search** |
| `SUPABASE_URL` | yes | `https://<ref>.supabase.co` |
| `SUPABASE_PUBLISHABLE_KEY` | yes | Read-only key; RLS allows `SELECT` only |
| `APP_ACCESS_KEY` | strongly recommended | Passcode gate for the public URL |
| `OPENAI_MODEL`, `EMBEDDING_MODEL`, `TAVILY_EXCLUDE_DOMAINS` | no | Optional overrides (same defaults as the CLI) |

> ⚠️ **do NOT add `SUPABASE_SECRET_KEY` to Railway.** The web service only ever reads from the vector store, so it never needs the write key. Keeping the write key off the server means a compromised web service cannot modify or delete your documents.

### Local Admin Ingest Variables

| Variable | Where | Notes |
|---|---|---|
| `SUPABASE_SECRET_KEY` | your local `.env` only | Write key used by `python -m deal_prep ingest`. Never commit it, never bake it into the image, never set it on Railway. |

## Tests

```bash
pytest tests/unit -v                 # offline, never reads .env, $0 (incl. Streamlit AppTest + deploy config)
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
