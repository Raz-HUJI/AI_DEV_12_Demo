# Deal-Prep Copilot — Build Prompts

| # | Phase | Focus |
|---|-------|-------|
| 1 | Phase 1 | Scaffolding, config, models, interfaces |
| 2 | Phase 2 | Ingestion: parser, chunking, pipeline |
| 3 | Phase 3 | Core: prompts, validator, renderer, orchestrator |
| 4 | Phase 4 | Adapters, factory, CLI |
| 5 | Phase 5 | Live smoke tests, ingestion, README |

---

## Prompt 1 — Phase 1: Scaffolding

```text
Read CLAUDE.md and PLAN.md. Execute Phase 1 only (scaffolding, .gitignore, .env.example, sql/setup_supabase.sql, config.py, models.py, providers/interfaces.py, and Phase 1 unit tests). Follow all guardrails in CLAUDE.md, run pytest tests/unit/test_models_and_config.py -v to verify, check off Phase 1 boxes in PLAN.md, and stop.
```

---

## Prompt 2 — Phase 2: Ingestion

```text
Read CLAUDE.md and PLAN.md. Execute Phase 2 only. First inspect the opening lines of the existing .md files in data/docs/ so parser.py accurately parses their file-type wording before implementing header-aware chunking, deterministic chunk IDs, ingestion/pipeline.py, and tests/unit/test_ingestion.py. Run pytest tests/unit -v, print a summary of how each file in data/docs/ was classified, check off Phase 2 boxes in PLAN.md, and stop.
```

---

## Prompt 3 — Phase 3: Core Engine

```text
Read CLAUDE.md and PLAN.md. Execute Phase 3 only (core/prompts.py, core/validator.py, core/renderer.py, core/orchestrator.py, providers/mocks.py, and all security/validator/fallback unit tests). Keep zero direct vendor SDK imports inside core/. Run pytest tests/unit -v until 100% green, check off Phase 3 boxes in PLAN.md, and stop.
```

---

## Prompt 4 — Phase 4: Adapters & CLI

```text
Read CLAUDE.md and PLAN.md. Execute Phase 4 only (OpenAI, Supabase, and Tavily adapters, providers/factory.py, cli.py, and adapter/CLI unit tests). Verify with pytest tests/unit -v, python -m deal_prep brief "Acme Corp" --competitor "RivalCo" --mock --trace, and python -m deal_prep ingest data/docs --dry-run. Check off Phase 4 boxes in PLAN.md and stop.
```

---

## Prompt 5 — Phase 5: Live Integration & README

```text
Read CLAUDE.md and PLAN.md. My .env is configured and sql/setup_supabase.sql has been executed in Supabase. Execute Phase 5 only: add tests/live/test_live_smoke.py, run python -m deal_prep ingest data/docs --rebuild, run pytest tests/unit -v and pytest tests/live -m live -v, execute one live CLI brief with --trace, and write a concise README.md. Check off Phase 5 boxes in PLAN.md and report final status and any edge cases observed.
```
