"""Deterministic brief pipeline: RAG -> web news (with fallback) -> synthesis -> validation.

Depends ONLY on `providers.interfaces` Protocols, never on vendor SDKs (CLAUDE.md guardrail 2).

Web status state machine (CLAUDE.md guardrail 7):
- skipped       `--no-web` (or no search provider configured); no outbound call.
- ok            the first query (days=request.news_days) returned hits.
- fallback_30d  the first query returned 0 hits, so exactly ONE retry with days=30 returned hits.
- empty         no hits, even after the single fallback (or news_days was already 30).
- unavailable   the provider raised; the brief is generated from RAG only.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone

from deal_prep.config import (
    RAG_TOP_K,
    SIMILARITY_THRESHOLD,
    WEB_FALLBACK_DAYS,
    WEB_MAX_RESULTS,
)
from deal_prep.core.prompts import (
    assign_handles,
    build_system_prompt,
    build_user_prompt,
    compose_public_web_query,
    compose_rag_query,
)
from deal_prep.core.validator import validate_brief
from deal_prep.models import (
    BriefRequest,
    BriefResult,
    RetrievedChunk,
    RunTelemetry,
    SearchResult,
    StrategicBrief,
    WebSearchBundle,
)
from deal_prep.providers.interfaces import (
    EmbeddingProvider,
    LLMProvider,
    VectorStore,
    WebSearchProvider,
)

CHARS_PER_TOKEN = 4
MAX_ERROR_CHARS = 200

# Estimated USD per 1M tokens: (input, output). Unknown models fall back to DEFAULT_LLM_PRICE.
# These are estimates for telemetry only; update when vendor pricing changes.
LLM_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "mock-llm": (0.0, 0.0),
}
DEFAULT_LLM_PRICE: tuple[float, float] = (2.50, 10.00)
EMBEDDING_PRICE_PER_1M: dict[str, float] = {
    "text-embedding-3-small": 0.02,
    "mock-embedding": 0.0,
}
DEFAULT_EMBEDDING_PRICE = 0.13


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def estimate_cost_usd(
    llm_model: str | None, prompt_tokens: int, completion_tokens: int,
    embedding_model: str | None, embedding_tokens: int,
) -> float:
    p_in, p_out = LLM_PRICE_PER_1M.get(llm_model or "", DEFAULT_LLM_PRICE)
    p_emb = EMBEDDING_PRICE_PER_1M.get(embedding_model or "", DEFAULT_EMBEDDING_PRICE)
    cost = (prompt_tokens * p_in + completion_tokens * p_out + embedding_tokens * p_emb) / 1_000_000
    return round(cost, 6)


def _safe_error(exc: Exception) -> str:
    """Short, single-line error summary. Adapters guarantee messages contain no secrets."""
    msg = " ".join(str(exc).split())[:MAX_ERROR_CHARS]
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _dedupe_results(results: list[SearchResult], limit: int) -> list[SearchResult]:
    seen: set[str] = set()
    out: list[SearchResult] = []
    for r in results:
        if r.url not in seen:
            seen.add(r.url)
            out.append(r)
    return out[:limit]


class BriefOrchestrator:
    """Runs one brief. All providers are injected; `clock`/`timer` are injectable for tests."""

    def __init__(
        self,
        embedder: EmbeddingProvider,
        store: VectorStore,
        llm: LLMProvider,
        search: WebSearchProvider | None = None,
        *,
        threshold: float = SIMILARITY_THRESHOLD,
        top_k: int = RAG_TOP_K,
        max_web_results: int = WEB_MAX_RESULTS,
        clock: Callable[[], str] = _utc_now,
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.embedder = embedder
        self.store = store
        self.llm = llm
        self.search = search
        self.threshold = threshold
        self.top_k = top_k
        self.max_web_results = max_web_results
        self.clock = clock
        self.timer = timer

    # -- steps ---------------------------------------------------------------------------

    def retrieve(self, query: str) -> tuple[list[RetrievedChunk], int]:
        vectors = self.embedder.embed([query])
        if len(vectors) != 1:
            raise ValueError(f"Embedding provider returned {len(vectors)} vectors for 1 query")
        chunks = self.store.search(vectors[0], threshold=self.threshold, top_k=self.top_k)
        # Defense in depth: never force low-relevance chunks, whatever the store returns.
        relevant = [c for c in chunks if c.similarity >= self.threshold]
        relevant.sort(key=lambda c: (-c.similarity, c.id))
        embedding_tokens = max(1, len(query) // CHARS_PER_TOKEN)
        return relevant[: self.top_k], embedding_tokens

    def search_web(self, request: BriefRequest) -> WebSearchBundle:
        if not request.include_web or self.search is None:
            return WebSearchBundle(status="skipped")

        query = compose_public_web_query(
            request.company_name, industry=request.industry, competitor=request.competitor
        )
        days = request.news_days
        bundle = WebSearchBundle(status="empty", query=query, days_requested=days, days_used=days)
        try:
            results = self.search.search_news(query, days=days, max_results=self.max_web_results)
            if results:
                bundle.status = "ok"
            elif days < WEB_FALLBACK_DAYS:
                bundle.days_used = WEB_FALLBACK_DAYS
                results = self.search.search_news(
                    query, days=WEB_FALLBACK_DAYS, max_results=self.max_web_results
                )
                bundle.status = "fallback_30d" if results else "empty"
        except Exception as exc:  # graceful degradation: brief continues from RAG only
            return WebSearchBundle(
                status="unavailable", query=query, days_requested=days,
                days_used=bundle.days_used, error=_safe_error(exc),
            )
        bundle.results = _dedupe_results(list(results), self.max_web_results)
        return bundle

    # -- pipeline ------------------------------------------------------------------------

    def run(self, request: BriefRequest) -> BriefResult:
        telemetry = RunTelemetry()
        latency = telemetry.step_latency_ms

        start = self.timer()
        rag_query = compose_rag_query(request)
        chunks, embedding_tokens = self.retrieve(rag_query)
        latency["rag"] = round((self.timer() - start) * 1000, 3)

        start = self.timer()
        web = self.search_web(request)
        latency["web"] = round((self.timer() - start) * 1000, 3)

        internal, web_sources = assign_handles(chunks, web.results)

        start = self.timer()
        response = self.llm.generate_structured(
            build_system_prompt(request.mode),
            build_user_prompt(request, internal, web_sources, web),
            StrategicBrief,
        )
        latency["synthesis"] = round((self.timer() - start) * 1000, 3)

        start = self.timer()
        brief, report = validate_brief(response.data, internal.keys(), web_sources.keys())
        latency["validation"] = round((self.timer() - start) * 1000, 3)

        embedding_model = getattr(self.embedder, "model", None)
        telemetry.chunk_count = len(chunks)
        telemetry.web_status = web.status
        telemetry.web_result_count = len(web.results)
        telemetry.llm_model = response.model
        telemetry.prompt_tokens = response.prompt_tokens
        telemetry.completion_tokens = response.completion_tokens
        telemetry.embedding_tokens = embedding_tokens
        telemetry.estimated_cost_usd = estimate_cost_usd(
            response.model, response.prompt_tokens, response.completion_tokens,
            embedding_model, embedding_tokens,
        )

        return BriefResult(
            request=request,
            brief=brief,
            internal_sources=internal,
            web_sources=web_sources,
            web=web,
            rag_query=rag_query,
            telemetry=telemetry,
            validation=report,
            generated_at=self.clock(),
        )
