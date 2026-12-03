"""OpenAI embedding adapter (default `text-embedding-3-small`, 1536 dims), batched requests."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from deal_prep.config import EMBEDDING_DIMENSIONS
from deal_prep.providers.interfaces import ProviderError

DEFAULT_EMBED_BATCH = 100
REQUEST_TIMEOUT_SECONDS = 60.0


class OpenAIEmbeddingProvider:
    """Satisfies `EmbeddingProvider`. Pass `client` to inject a fake in tests."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "text-embedding-3-small",
        dimensions: int = EMBEDDING_DIMENSIONS,
        batch_size: int = DEFAULT_EMBED_BATCH,
        client: Any | None = None,
    ) -> None:
        if client is None:
            from openai import OpenAI

            client = OpenAI(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=2)
        self._client = client
        self.model = model
        self.dimensions = dimensions
        self.batch_size = max(1, batch_size)
        self.total_tokens = 0  # cumulative usage reported by the API

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            # The API rejects empty strings; a single space keeps positions aligned.
            batch = [t if t.strip() else " " for t in texts[start : start + self.batch_size]]
            try:
                response = self._client.embeddings.create(model=self.model, input=batch)
            except Exception as exc:
                raise ProviderError(f"OpenAI embedding request failed ({type(exc).__name__})") from exc

            data = sorted(response.data, key=lambda d: d.index)
            if len(data) != len(batch):
                raise ProviderError(
                    f"OpenAI returned {len(data)} embeddings for {len(batch)} inputs"
                )
            for item in data:
                if len(item.embedding) != self.dimensions:
                    raise ProviderError(
                        f"Embedding dimension mismatch: got {len(item.embedding)}, "
                        f"expected {self.dimensions} (check EMBEDDING_MODEL)"
                    )
                vectors.append(list(item.embedding))
            usage = getattr(response, "usage", None)
            self.total_tokens += int(getattr(usage, "total_tokens", 0) or 0)
        return vectors
