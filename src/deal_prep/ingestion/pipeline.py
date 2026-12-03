"""Ingestion pipeline: discover .md files -> parse/chunk -> batch embed -> idempotent upsert.

Depends ONLY on `providers.interfaces` Protocols (never on vendor SDKs).

Modes:
- dry_run: parse + chunk + report; no embedding, no DB calls (embedder/store may be None).
- default: per-file replace (delete_by_source, then upsert) so shrunk files leave no stale chunks.
- rebuild: clear the whole store once, then upsert every file.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from deal_prep.ingestion.parser import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_OVERLAP_RATIO,
    parse_and_chunk,
)
from deal_prep.models import DocumentChunk
from deal_prep.providers.interfaces import EmbeddingProvider, VectorStore

DEFAULT_BATCH_SIZE = 64


class IngestionError(Exception):
    """Raised for user-facing ingestion problems (bad path, unreadable file, provider mismatch)."""


@dataclass
class FileSummary:
    source_file: str
    doc_type: str
    detected_by: str
    title: str
    chunk_count: int
    token_estimate: int
    sections: list[str] = field(default_factory=list)


@dataclass
class IngestReport:
    docs_dir: str
    dry_run: bool
    rebuild: bool
    files: list[FileSummary] = field(default_factory=list)
    chunks_written: int = 0
    chunks_deleted: int = 0

    @property
    def total_chunks(self) -> int:
        return sum(f.chunk_count for f in self.files)


def discover_markdown(docs_dir: str | Path) -> list[Path]:
    root = Path(docs_dir)
    if not root.is_dir():
        raise IngestionError(f"Docs directory not found: {root}")
    return sorted(p for p in root.rglob("*.md") if p.is_file())


def load_chunks(
    docs_dir: str | Path,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_ratio: float = DEFAULT_OVERLAP_RATIO,
) -> list[tuple[FileSummary, list[DocumentChunk]]]:
    root = Path(docs_dir)
    out = []
    for path in discover_markdown(root):
        source_file = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise IngestionError(f"{source_file} is not valid UTF-8 text") from exc
        doc, chunks = parse_and_chunk(text, source_file, max_tokens, overlap_ratio)
        summary = FileSummary(
            source_file=source_file,
            doc_type=doc.doc_type,
            detected_by=doc.detected_by,
            title=doc.title,
            chunk_count=len(chunks),
            token_estimate=sum(c.metadata["token_estimate"] for c in chunks),
            sections=[c.section_header for c in chunks],
        )
        out.append((summary, chunks))
    return out


def _embed_all(
    embedder: EmbeddingProvider, chunks: Sequence[DocumentChunk], batch_size: int
) -> list[list[float]]:
    vectors: list[list[float]] = []
    for start in range(0, len(chunks), batch_size):
        batch = [c.content for c in chunks[start : start + batch_size]]
        result = embedder.embed(batch)
        if len(result) != len(batch):
            raise IngestionError(
                f"Embedding provider returned {len(result)} vectors for {len(batch)} inputs"
            )
        for vec in result:
            if len(vec) != embedder.dimensions:
                raise IngestionError(
                    f"Embedding dimension mismatch: got {len(vec)}, expected {embedder.dimensions}"
                )
        vectors.extend(result)
    return vectors


def ingest_directory(
    docs_dir: str | Path,
    embedder: EmbeddingProvider | None = None,
    store: VectorStore | None = None,
    *,
    dry_run: bool = False,
    rebuild: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_ratio: float = DEFAULT_OVERLAP_RATIO,
) -> IngestReport:
    loaded = load_chunks(docs_dir, max_tokens, overlap_ratio)
    report = IngestReport(docs_dir=str(docs_dir), dry_run=dry_run, rebuild=rebuild)
    report.files = [summary for summary, _ in loaded]

    if dry_run:
        return report
    if embedder is None or store is None:
        raise IngestionError("An embedding provider and vector store are required unless dry_run=True")

    # Embed everything before touching the store, so a failed embed never leaves a half-cleared DB.
    embedded = [(chunks, _embed_all(embedder, chunks, batch_size)) for _, chunks in loaded if chunks]

    if rebuild:
        store.clear()
    else:
        for summary, _ in loaded:
            report.chunks_deleted += store.delete_by_source(summary.source_file)

    for chunks, vectors in embedded:
        report.chunks_written += store.upsert(chunks, vectors)
    return report


def format_report(report: IngestReport) -> str:
    mode = "DRY RUN (no embeddings, no DB writes)" if report.dry_run else (
        "REBUILD" if report.rebuild else "PER-FILE REPLACE"
    )
    rows = [
        f"Ingest {report.docs_dir} — {mode}",
        f"{'FILE':<42} {'DOC_TYPE':<13} {'DETECTED BY':<11} {'CHUNKS':>6} {'~TOKENS':>8}",
    ]
    for f in report.files:
        rows.append(
            f"{f.source_file:<42} {f.doc_type:<13} {f.detected_by:<11} "
            f"{f.chunk_count:>6} {f.token_estimate:>8}"
        )
    rows.append(f"{len(report.files)} file(s), {report.total_chunks} chunk(s).")
    if not report.dry_run:
        rows.append(f"Deleted {report.chunks_deleted}, wrote {report.chunks_written} chunk(s).")
    if not report.files:
        rows.append("WARNING: no .md files found.")
    return "\n".join(rows)
