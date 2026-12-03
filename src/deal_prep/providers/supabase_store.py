"""Supabase pgvector adapter.

Key isolation (CLAUDE.md guardrail 3):
- `ingest` builds this store with SUPABASE_SECRET_KEY (`read_only=False`) for upsert/delete/clear.
- `brief` builds it with the read-only SUPABASE_PUBLISHABLE_KEY (`read_only=True`); write methods refuse
  to run, and RLS on `documents` only allows SELECT for the `anon` role (publishable keys map to it).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from deal_prep.models import DOC_TYPES, DocType, DocumentChunk, RetrievedChunk
from deal_prep.providers.interfaces import ProviderError

TABLE = "documents"
MATCH_RPC = "match_documents"
UPSERT_BATCH = 100
MAX_ERROR_CHARS = 200


def _fail(action: str, exc: Exception) -> ProviderError:
    detail = " ".join(str(getattr(exc, "message", "") or exc).split())[:MAX_ERROR_CHARS]
    suffix = f": {detail}" if detail else ""
    return ProviderError(f"Supabase {action} failed ({type(exc).__name__}){suffix}")


class SupabaseVectorStore:
    """Satisfies `VectorStore`. Pass `client` to inject a fake in tests."""

    def __init__(
        self,
        url: str | None = None,
        key: str | None = None,
        *,
        read_only: bool = True,
        client: Any | None = None,
    ) -> None:
        if client is None:
            if not url or not key:
                raise ProviderError("Supabase URL and key are required")
            from supabase import create_client

            client = create_client(url, key)
        self._client = client
        self.read_only = read_only

    # -- writes (secret key only) ---------------------------------------------------------

    def _require_write(self) -> None:
        if self.read_only:
            raise ProviderError(
                "This Supabase store is read-only (publishable key); writes require SUPABASE_SECRET_KEY"
            )

    def upsert(self, chunks: Sequence[DocumentChunk], embeddings: Sequence[Sequence[float]]) -> int:
        self._require_write()
        if len(chunks) != len(embeddings):
            raise ProviderError(f"{len(chunks)} chunks but {len(embeddings)} embeddings")
        rows = [
            {
                "id": c.id,
                "source_file": c.source_file,
                "doc_type": c.doc_type,
                "section_header": c.section_header,
                "content": c.content,
                "metadata": {**c.metadata, "chunk_index": c.chunk_index},
                "embedding": [float(x) for x in emb],
            }
            for c, emb in zip(chunks, embeddings)
        ]
        written = 0
        for start in range(0, len(rows), UPSERT_BATCH):
            batch = rows[start : start + UPSERT_BATCH]
            try:
                self._client.table(TABLE).upsert(batch, on_conflict="id").execute()
            except Exception as exc:
                raise _fail("upsert", exc) from exc
            written += len(batch)
        return written

    def delete_by_source(self, source_file: str) -> int:
        self._require_write()
        try:
            resp = self._client.table(TABLE).delete().eq("source_file", source_file).execute()
        except Exception as exc:
            raise _fail("delete", exc) from exc
        return len(resp.data or [])

    def clear(self) -> None:
        self._require_write()
        try:
            # PostgREST refuses unfiltered deletes; every row has a non-empty id.
            self._client.table(TABLE).delete().neq("id", "").execute()
        except Exception as exc:
            raise _fail("clear", exc) from exc

    # -- read (publishable key) ----------------------------------------------------------

    def search(
        self,
        query_embedding: Sequence[float],
        threshold: float,
        top_k: int,
        doc_type: DocType | None = None,
    ) -> list[RetrievedChunk]:
        params = {
            "query_embedding": [float(x) for x in query_embedding],
            "match_threshold": float(threshold),
            "match_count": int(top_k),
            "filter_doc_type": doc_type,
        }
        try:
            resp = self._client.rpc(MATCH_RPC, params).execute()
        except Exception as exc:
            raise _fail("match_documents RPC", exc) from exc

        chunks: list[RetrievedChunk] = []
        for row in resp.data or []:
            similarity = float(row.get("similarity") or 0.0)
            if similarity < threshold:
                continue
            chunks.append(
                RetrievedChunk(
                    id=str(row["id"]),
                    source_file=row.get("source_file") or "unknown",
                    doc_type=row.get("doc_type") if row.get("doc_type") in DOC_TYPES else "general",
                    section_header=row.get("section_header") or "",
                    content=row.get("content") or "",
                    similarity=max(-1.0, min(1.0, similarity)),
                    metadata=row.get("metadata") or {},
                )
            )
        chunks.sort(key=lambda c: (-c.similarity, c.id))
        return chunks[:top_k]
