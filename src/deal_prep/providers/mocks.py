"""Deterministic, offline mock providers for `--mock` runs and pytest ($0, no network).

All mocks satisfy the Protocols in `providers.interfaces` and record their calls for assertions.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence

from deal_prep.models import (
    CitedPoint,
    DocType,
    DocumentChunk,
    ObjectionCounter,
    RetrievedChunk,
    SearchResult,
    StrategicBrief,
)
from deal_prep.providers.interfaces import LLMResponse, T, WebSearchError

MOCK_DIMENSIONS = 1536
_WORD = re.compile(r"[a-z0-9]+")


# ----------------------------------------------------------------------------- embeddings


class MockEmbeddingProvider:
    """Hashed bag-of-words embeddings: deterministic, L2-normalized, similar text -> similar vector."""

    model = "mock-embedding"

    def __init__(self, dimensions: int = MOCK_DIMENSIONS) -> None:
        self.dimensions = dimensions
        self.calls: list[list[str]] = []

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for word in _WORD.findall(text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            vec[int.from_bytes(digest[:4], "big") % self.dimensions] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._vector(t) for t in texts]


# ----------------------------------------------------------------------------- vector store


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


class MockVectorStore:
    """In-memory store.

    - Upserted chunks are scored by real cosine similarity.
    - `canned` results (fixed similarity) simulate a populated pgvector DB for `--mock` briefs;
      they are filtered by `threshold` exactly like the `match_documents` RPC.
    """

    def __init__(self, canned: Sequence[RetrievedChunk] | None = None) -> None:
        self.rows: dict[str, tuple[DocumentChunk, list[float]]] = {}
        self.canned = list(canned or [])
        self.search_calls: list[dict] = []

    def upsert(self, chunks: Sequence[DocumentChunk], embeddings: Sequence[Sequence[float]]) -> int:
        for chunk, emb in zip(chunks, embeddings, strict=True):
            self.rows[chunk.id] = (chunk, list(emb))
        return len(chunks)

    def delete_by_source(self, source_file: str) -> int:
        doomed = [k for k, (c, _) in self.rows.items() if c.source_file == source_file]
        for k in doomed:
            del self.rows[k]
        return len(doomed)

    def clear(self) -> None:
        self.rows.clear()

    def search(
        self,
        query_embedding: Sequence[float],
        threshold: float,
        top_k: int,
        doc_type: DocType | None = None,
    ) -> list[RetrievedChunk]:
        self.search_calls.append({"threshold": threshold, "top_k": top_k, "doc_type": doc_type})
        hits = [
            RetrievedChunk(
                id=c.id, source_file=c.source_file, doc_type=c.doc_type,
                section_header=c.section_header, content=c.content, metadata=c.metadata,
                similarity=round(_cosine(query_embedding, emb), 6),
            )
            for c, emb in self.rows.values()
        ]
        hits += [c.model_copy() for c in self.canned]
        hits = [h for h in hits if h.similarity >= threshold]
        if doc_type:
            hits = [h for h in hits if h.doc_type == doc_type]
        hits.sort(key=lambda h: (-h.similarity, h.id))
        return hits[:top_k]

    @classmethod
    def with_demo_data(cls) -> "MockVectorStore":
        return cls(canned=demo_chunks())


def demo_chunks() -> list[RetrievedChunk]:
    """Synthetic internal chunks mirroring the corpus style (one is below the 0.45 threshold)."""
    def chunk(i: int, src: str, dt: DocType, sec: str, body: str, sim: float) -> RetrievedChunk:
        content = f"[Doc: {src} | Type: {dt} | Section: {sec}]\n{body}"
        return RetrievedChunk(id=f"mock-{i}", source_file=src, doc_type=dt,
                              section_header=sec, content=content, similarity=sim)

    return [
        chunk(1, "pricing_enterprise_Q4_2026.md", "pricing", "Pricing Guide > Enterprise Tier",
              "Enterprise tier lists at $96,000/year for up to 250 seats; annual prepay earns 8%.", 0.82),
        chunk(2, "battlecard_rivalco.md", "battlecard", "RivalCo > Where We Win",
              "We win on real-time ingestion (sub-second) and transparent usage-based overage.", 0.74),
        chunk(3, "playbook_objection_handling.md", "playbook", "Objections > Cost",
              "When price is raised, anchor on 45-day FastTrack time-to-value and TCO.", 0.66),
        chunk(4, "casestudy_apex_financial.md", "case_study", "Results",
              "Apex Financial cut reporting latency by 72% within one quarter.", 0.58),
        chunk(5, "notes_misc.md", "general", "Misc", "Unrelated holiday party notes.", 0.31),
    ]


# ----------------------------------------------------------------------------- web search


def demo_news() -> list[SearchResult]:
    return [
        SearchResult(title="Acme Corp announces new data platform initiative",
                     url="https://news.example.com/acme-data-platform",
                     source_domain="news.example.com", published_date="2026-12-01",
                     snippet="Acme Corp said it will consolidate analytics vendors in 2027.", score=0.91),
        SearchResult(title="Acme Corp appoints new CFO",
                     url="https://biz.example.org/acme-cfo",
                     source_domain="biz.example.org", published_date="2026-11-30",
                     snippet="The incoming CFO has emphasized cost discipline across IT spend.", score=0.84),
    ]


class MockWebSearchProvider:
    """Scripted news search.

    `results_by_days` maps a `days` value to results (or an Exception instance to raise);
    unmapped `days` use `default`. Every call is recorded as (query, days, max_results).
    """

    def __init__(
        self,
        results_by_days: dict[int, list[SearchResult] | Exception] | None = None,
        default: list[SearchResult] | Exception | None = None,
    ) -> None:
        self.results_by_days = results_by_days or {}
        self.default = demo_news() if default is None else default
        self.calls: list[tuple[str, int, int]] = []

    def search_news(self, query: str, days: int, max_results: int = 5) -> list[SearchResult]:
        self.calls.append((query, days, max_results))
        outcome = self.results_by_days.get(days, self.default)
        if isinstance(outcome, Exception):
            raise outcome
        return list(outcome)[:max_results]


class FailingWebSearchProvider(MockWebSearchProvider):
    def __init__(self, message: str = "search provider timed out after retry") -> None:
        super().__init__(default=WebSearchError(message))


# ----------------------------------------------------------------------------- LLM


_INT_IDS = re.compile(r'<chunk id="(INT-\d+)"')
_WEB_IDS = re.compile(r'<result id="(WEB-\d+)"')
_TAG = r"<{0}>(.*?)</{0}>"


def _tag(prompt: str, name: str, default: str) -> str:
    m = re.search(_TAG.format(name), prompt, re.DOTALL)
    return m.group(1).strip() if m else default


class MockLLMProvider:
    """Returns a valid `StrategicBrief` citing only handles present in the prompt.

    Pass `canned` (a StrategicBrief or dict) to return a fixed payload, e.g. to test the validator.
    """

    model = "mock-llm"

    def __init__(self, canned: StrategicBrief | dict | None = None) -> None:
        self.canned = canned
        self.calls: list[tuple[str, str]] = []

    def generate_structured(self, system_prompt: str, user_prompt: str, schema: type[T]) -> LLMResponse[T]:
        self.calls.append((system_prompt, user_prompt))
        if self.canned is not None:
            raw = self.canned.model_dump() if isinstance(self.canned, StrategicBrief) else self.canned
        else:
            raw = self._synthesize(user_prompt).model_dump()
        data = schema.model_validate(raw)
        return LLMResponse(
            data=data,
            model=self.model,
            prompt_tokens=(len(system_prompt) + len(user_prompt)) // 4,
            completion_tokens=len(data.model_dump_json()) // 4,
        )

    @staticmethod
    def _synthesize(prompt: str) -> StrategicBrief:
        ints, webs = _INT_IDS.findall(prompt), _WEB_IDS.findall(prompt)
        company = _tag(prompt, "company", "the account")
        competitor = _tag(prompt, "competitor", "not specified")
        mode = _tag(prompt, "mode", "exec")
        vs = f" against {competitor}" if competitor != "not specified" else ""

        if mode == "tech":
            summary = (f"Technical deep-dive with {company}{vs}: lead with real-time architecture, "
                       "integration coverage, and a de-risked implementation plan.")
        else:
            summary = (f"Executive meeting with {company}{vs}: position on time-to-value and total "
                       "cost of ownership, and secure agreement on a scoped pilot.")

        internal = [CitedPoint(text=f"Internal evidence point {i + 1} supports our positioning.",
                               citations=[h]) for i, h in enumerate(ints[:3])]
        news = [CitedPoint(text=f"Recent public signal {i + 1} about {company}.", citations=[h])
                for i, h in enumerate(webs[:3])]
        objections = []
        if ints:
            objections.append(ObjectionCounter(
                objection="Your platform costs more than the alternative.",
                counter="Reframe on time-to-value and total cost of ownership.",
                citations=ints[-1:],
            ))
        talking = [CitedPoint(text="Confirm decision criteria, timeline, and budget owner.")]
        if webs:
            talking.insert(0, CitedPoint(text="Connect our value to their latest public initiative.",
                                         citations=webs[:1]))
        gaps = []
        if not ints:
            gaps.append("No internal documents met the relevance threshold; verify pricing manually.")
        if not webs:
            gaps.append("No recent public news available; confirm current priorities in discovery.")
        return StrategicBrief(
            executive_summary=summary,
            internal_positioning_and_pricing=internal,
            recent_news_signals=news,
            objection_handling=objections,
            recommended_talking_points=talking,
            knowledge_gaps=gaps,
        )
