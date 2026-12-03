"""Provider Protocols. `core/orchestrator.py` and `ingestion/pipeline.py` import ONLY from here.

Swapping a vendor = write a new adapter that satisfies these Protocols + change `.env`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

from deal_prep.models import DocType, DocumentChunk, RetrievedChunk, SearchResult

T = TypeVar("T", bound=BaseModel)


class ProviderError(Exception):
    """Base error raised by adapters. Messages must never contain secrets."""


class WebSearchError(ProviderError):
    """Web search failed after the adapter's retries (orchestrator degrades to `unavailable`)."""


@dataclass(frozen=True)
class LLMResponse(Generic[T]):
    """Parsed structured output plus token usage for telemetry."""

    data: T
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


@runtime_checkable
class EmbeddingProvider(Protocol):
    model: str
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed texts in order; returns one vector of length `dimensions` per input."""
        ...


@runtime_checkable
class LLMProvider(Protocol):
    model: str

    def generate_structured(
        self, system_prompt: str, user_prompt: str, schema: type[T]
    ) -> LLMResponse[T]:
        """Return a response parsed and validated against the Pydantic `schema`."""
        ...


@runtime_checkable
class VectorStore(Protocol):
    def upsert(self, chunks: Sequence[DocumentChunk], embeddings: Sequence[Sequence[float]]) -> int:
        """Insert or replace chunks by id. Returns rows written. Requires write credentials."""
        ...

    def delete_by_source(self, source_file: str) -> int:
        """Delete all chunks for one source file (per-file replace). Returns rows deleted."""
        ...

    def clear(self) -> None:
        """Delete every chunk (used by `ingest --rebuild`)."""
        ...

    def search(
        self,
        query_embedding: Sequence[float],
        threshold: float,
        top_k: int,
        doc_type: DocType | None = None,
    ) -> list[RetrievedChunk]:
        """Return up to `top_k` chunks with similarity >= `threshold`, best first."""
        ...


@runtime_checkable
class WebSearchProvider(Protocol):
    def search_news(self, query: str, days: int, max_results: int = 5) -> list[SearchResult]:
        """Return sanitized news hits from the last `days` days. Raises WebSearchError on failure."""
        ...
