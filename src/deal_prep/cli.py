"""`argparse` CLI: `python -m deal_prep ingest ...` and `python -m deal_prep brief ...`.

stdout carries only the artifact (brief or ingest report); progress, telemetry and errors go to
stderr. Errors are printed as one clean line (no tracebacks) with known secrets redacted.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from deal_prep.config import DEFAULT_NEWS_DAYS, ConfigError, load_brief_config, load_ingest_config
from deal_prep.models import BriefRequest, BriefResult

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130

OUTPUT_DIR = Path("outputs")
SECRET_ENV_VARS = ("OPENAI_API_KEY", "TAVILY_API_KEY", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SECRET_KEY")
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


class UsageError(Exception):
    """Bad user input (exit code 2)."""


# ----------------------------------------------------------------------------- helpers


def _log(message: str) -> None:
    print(f"[deal-prep] {message}", file=sys.stderr)


def redact(message: str) -> str:
    """Replace any configured secret value that leaked into a message."""
    for name in SECRET_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if len(value) >= 8:
            message = message.replace(value, "***")
    return message


def slugify(text: str) -> str:
    return _SLUG_STRIP.sub("-", text.lower()).strip("-")[:60].strip("-") or "brief"


def default_output_path(result: BriefResult, fmt: str) -> Path:
    date = result.generated_at[:10]  # YYYY-MM-DD (UTC) from the orchestrator clock
    return OUTPUT_DIR / f"{slugify(result.request.company_name)}_{date}.{fmt}"


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err.get("loc", ())) or "input"
        parts.append(f"{field}: {err.get('msg', 'invalid value')}")
    return "Invalid input — " + "; ".join(parts)


def format_summary(result: BriefResult, saved_to: Path) -> str:
    t = result.telemetry
    return (
        f"Done in {t.total_latency_ms:,.0f} ms | chunks: {t.chunk_count} | "
        f"web: {t.web_status} ({t.web_result_count}) | "
        f"tokens: {t.prompt_tokens:,} in / {t.completion_tokens:,} out / {t.embedding_tokens:,} emb | "
        f"est. cost: ${t.estimated_cost_usd:.4f} | saved: {saved_to.as_posix()}"
    )


def _configure_streams() -> None:
    # Never crash on a legacy console code page because of '§' or '—' in a brief.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


# ----------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="deal_prep",
        description="Deal-Prep Copilot: 1-page cited B2B meeting briefs from internal docs + recent news.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="{ingest,brief}")

    ingest = sub.add_parser("ingest", help="Chunk, embed and upsert Markdown docs into Supabase.")
    ingest.add_argument("docs_dir", help="Directory containing .md documents (searched recursively).")
    ingest.add_argument("--rebuild", action="store_true", help="Clear the store, then re-ingest everything.")
    ingest.add_argument("--dry-run", action="store_true",
                        help="Parse and chunk only; no embeddings, no DB writes, no keys needed.")

    brief = sub.add_parser("brief", help="Generate a 1-page strategic meeting brief.")
    brief.add_argument("company_name", help="Target company (public name; used for web search).")
    brief.add_argument("--competitor", help="Public competitor name (may be used in web search).")
    brief.add_argument("--industry", help="Public industry label (may be used in web search).")
    brief.add_argument("--context", help="Private meeting context (internal only; never sent to web search).")
    brief.add_argument("--mode", choices=["exec", "tech"], default="exec", help="Brief focus (default: exec).")
    brief.add_argument("--news-days", type=int, default=DEFAULT_NEWS_DAYS,
                       help=f"News look-back window in days, 1-30 (default: {DEFAULT_NEWS_DAYS}).")
    brief.add_argument("--format", dest="fmt", choices=["md", "json"], default="md",
                       help="Output format (default: md).")
    brief.add_argument("--output", type=Path,
                       help="Output file path (default: outputs/{slug}_{YYYY-MM-DD}.{ext}).")
    brief.add_argument("--no-web", action="store_true", help="Skip web news search (internal sources only).")
    brief.add_argument("--mock", action="store_true", help="Offline dry run with mock providers ($0).")
    brief.add_argument("--trace", action="store_true", help="Append the retrieval/telemetry trace section.")
    return parser


# ----------------------------------------------------------------------------- commands


def run_ingest(args: argparse.Namespace) -> int:
    from deal_prep.ingestion.pipeline import format_report, ingest_directory

    if args.dry_run:
        _log(f"Dry run: parsing {args.docs_dir} (no embeddings, no DB writes)...")
        report = ingest_directory(args.docs_dir, dry_run=True, rebuild=args.rebuild)
    else:
        from deal_prep.providers.factory import build_ingest_providers

        config = load_ingest_config()
        embedder, store = build_ingest_providers(config)
        mode = "rebuild" if args.rebuild else "per-file replace"
        _log(f"Ingesting {args.docs_dir} ({mode}, embeddings: {config.embedding_model})...")
        report = ingest_directory(args.docs_dir, embedder, store, rebuild=args.rebuild)
    print(format_report(report))
    _log(f"Ingest complete: {len(report.files)} file(s), {report.total_chunks} chunk(s).")
    return EXIT_OK


def run_brief(args: argparse.Namespace) -> int:
    from deal_prep.core.orchestrator import BriefOrchestrator
    from deal_prep.core.renderer import render
    from deal_prep.providers.factory import build_brief_providers

    try:
        request = BriefRequest(
            company_name=args.company_name,
            competitor=args.competitor,
            industry=args.industry,
            context=args.context,
            mode=args.mode,
            news_days=args.news_days,
            include_web=not args.no_web,
        )
    except ValidationError as exc:
        raise UsageError(_format_validation_error(exc)) from None

    config = load_brief_config(mock=args.mock, require_web=request.include_web)
    providers = build_brief_providers(config, include_web=request.include_web)
    label = "MOCK" if config.mock else f"{config.llm_provider}:{config.openai_model}"
    _log(f"Generating {request.mode} brief for {request.company_name!r} ({label})...")

    orchestrator = BriefOrchestrator(
        providers.embedder, providers.store, providers.llm, providers.search
    )
    result = orchestrator.run(request)
    output = render(result, fmt=args.fmt, trace=args.trace)

    path = args.output or default_output_path(result, args.fmt)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(output, encoding="utf-8", newline="\n")

    sys.stdout.write(output)
    sys.stdout.flush()
    _log(format_summary(result, path))
    return EXIT_OK


# ----------------------------------------------------------------------------- main


def main(argv: Sequence[str] | None = None) -> int:
    _configure_streams()
    args = build_parser().parse_args(argv)
    handler = run_ingest if args.command == "ingest" else run_brief
    try:
        return handler(args)
    except (UsageError, ConfigError) as exc:
        print(f"error: {redact(str(exc))}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    except Exception as exc:  # clean one-line message; never a traceback that could expose secrets
        detail = " ".join(str(exc).split())[:300]
        msg = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
        print(f"error: {redact(msg)}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
