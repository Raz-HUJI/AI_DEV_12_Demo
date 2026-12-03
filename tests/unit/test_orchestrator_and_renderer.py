"""Phase 3: web fallback state machine, RAG threshold, telemetry, exec/tech rendering, JSON export."""

from __future__ import annotations

import json
import re

import pytest

from deal_prep.core.orchestrator import BriefOrchestrator, estimate_cost_usd
from deal_prep.core.renderer import hydrate_handle, render, render_json, render_markdown
from deal_prep.models import BriefRequest, RetrievedChunk, SearchResult, StrategicBrief
from deal_prep.providers.interfaces import (
    EmbeddingProvider,
    LLMProvider,
    VectorStore,
    WebSearchError,
    WebSearchProvider,
)
from deal_prep.providers.mocks import (
    FailingWebSearchProvider,
    MockEmbeddingProvider,
    MockLLMProvider,
    MockVectorStore,
    MockWebSearchProvider,
    demo_chunks,
    demo_news,
)

FIXED_TIME = "2026-12-02T09:30:00+00:00"


class StepTimer:
    """Deterministic perf_counter: advances 5 ms per call."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        self.t += 0.005
        return self.t


def make(search=None, store=None, llm=None, **kw) -> BriefOrchestrator:
    return BriefOrchestrator(
        MockEmbeddingProvider(), store or MockVectorStore.with_demo_data(), llm or MockLLMProvider(),
        search, clock=lambda: FIXED_TIME, timer=StepTimer(), **kw,
    )


def req(**kw) -> BriefRequest:
    return BriefRequest(**{"company_name": "Acme Corp", "competitor": "RivalCo", **kw})


def test_mocks_satisfy_protocols():
    assert isinstance(MockEmbeddingProvider(), EmbeddingProvider)
    assert isinstance(MockVectorStore(), VectorStore)
    assert isinstance(MockLLMProvider(), LLMProvider)
    assert isinstance(MockWebSearchProvider(), WebSearchProvider)


# ============================================================================ fallback states


def test_status_ok_single_call():
    search = MockWebSearchProvider()
    result = make(search).run(req())
    assert result.web.status == "ok" and result.telemetry.web_status == "ok"
    assert [c[1] for c in search.calls] == [2]
    assert result.web.days_requested == result.web.days_used == 2
    assert list(result.web_sources) == ["WEB-1", "WEB-2"]


def test_status_fallback_30d_exactly_one_retry():
    search = MockWebSearchProvider(results_by_days={2: [], 30: demo_news()[:1]})
    result = make(search).run(req())
    assert result.web.status == "fallback_30d"
    assert [c[1] for c in search.calls] == [2, 30]
    assert search.calls[0][0] == search.calls[1][0]  # same public query
    assert result.web.days_used == 30 and len(result.web_sources) == 1


def test_status_empty_after_fallback():
    search = MockWebSearchProvider(default=[])
    result = make(search).run(req())
    assert result.web.status == "empty"
    assert [c[1] for c in search.calls] == [2, 30]
    assert result.web_sources == {} and result.brief.recent_news_signals == []


def test_status_empty_without_fallback_when_already_30_days():
    search = MockWebSearchProvider(default=[])
    result = make(search).run(req(news_days=30))
    assert result.web.status == "empty" and [c[1] for c in search.calls] == [30]


@pytest.mark.parametrize(
    "search",
    [FailingWebSearchProvider(),
     MockWebSearchProvider(results_by_days={2: [], 30: WebSearchError("HTTP 503 after retry")}),
     MockWebSearchProvider(default=TimeoutError("read timeout"))],
    ids=["first-call-fails", "fallback-call-fails", "unexpected-exception"],
)
def test_status_unavailable_degrades_to_rag_only(search):
    result = make(search).run(req())
    assert result.web.status == "unavailable" and result.web.error
    assert result.web_sources == {} and result.brief.recent_news_signals == []
    assert len(result.internal_sources) == 4  # brief still generated from RAG
    assert result.brief.internal_positioning_and_pricing
    assert len(search.calls) <= 2


def test_status_skipped_with_no_web_flag():
    search = MockWebSearchProvider()
    result = make(search).run(req(include_web=False))
    assert result.web.status == "skipped" and search.calls == []
    assert make(None).run(req()).web.status == "skipped"


def test_web_results_deduped_and_capped():
    dup = demo_news() + demo_news() + [
        SearchResult(title=f"t{i}", url=f"https://x{i}.example.com", source_domain=f"x{i}.example.com")
        for i in range(5)]
    search = MockWebSearchProvider(default=dup)
    search.search_news = lambda q, days, max_results=5: dup  # provider ignoring max_results
    result = make(search).run(req())
    urls = [r.url for r in result.web.results]
    assert len(urls) == 5 and len(set(urls)) == 5


# ============================================================================ RAG


def test_rag_threshold_and_top_k_passed_to_store():
    store = MockVectorStore.with_demo_data()
    result = make(MockWebSearchProvider(), store=store).run(req())
    assert store.search_calls == [{"threshold": 0.45, "top_k": 8, "doc_type": None}]
    assert all(c.similarity >= 0.45 for c in result.internal_sources.values())
    assert "notes_misc.md" not in {c.source_file for c in result.internal_sources.values()}


def test_orchestrator_filters_low_relevance_even_if_store_leaks():
    class LeakyStore(MockVectorStore):
        def search(self, query_embedding, threshold, top_k, doc_type=None):
            return [c.model_copy() for c in demo_chunks()]  # ignores threshold, unsorted

    result = make(MockWebSearchProvider(), store=LeakyStore()).run(req())
    sims = [c.similarity for c in result.internal_sources.values()]
    assert min(sims) >= 0.45 and sims == sorted(sims, reverse=True)


def test_no_relevant_chunks_yields_gap_not_forced_context():
    store = MockVectorStore(canned=[demo_chunks()[-1]])  # only the 0.31 chunk
    llm = MockLLMProvider()
    result = make(MockWebSearchProvider(), store=store, llm=llm).run(req())
    assert result.internal_sources == {}
    assert "<chunk id=" not in llm.calls[0][1]
    assert any("relevance threshold" in g for g in result.brief.knowledge_gaps)


# ============================================================================ telemetry


def test_telemetry_captured():
    result = make(MockWebSearchProvider()).run(req())
    t = result.telemetry
    assert list(t.step_latency_ms) == ["rag", "web", "synthesis", "validation"]
    assert all(v == pytest.approx(5.0) for v in t.step_latency_ms.values())
    assert t.total_latency_ms == pytest.approx(20.0)
    assert t.chunk_count == 4 and t.web_result_count == 2 and t.llm_model == "mock-llm"
    assert t.prompt_tokens > 0 and t.completion_tokens > 0 and t.embedding_tokens > 0
    assert t.estimated_cost_usd == 0.0  # mock models are free


def test_cost_estimate_for_priced_models():
    cost = estimate_cost_usd("unknown-model", 1_000_000, 100_000, "text-embedding-3-small", 1_000_000)
    assert cost == pytest.approx(2.50 + 1.00 + 0.02)


# ============================================================================ rendering


SECTION_RE = re.compile(r"^## (\d)\. ", re.M)


def test_markdown_has_exact_six_sections_and_provenance():
    md = render_markdown(make(MockWebSearchProvider()).run(req()))
    assert md.startswith("# Strategic Brief: Acme Corp\n")
    assert SECTION_RE.findall(md) == ["1", "2", "3", "4", "5", "6"]
    assert "**Provenance**" in md and "status `ok`" in md and "## Trace" not in md
    assert "**Competitor:** RivalCo" in md and "**Date:** 2026-12-02" in md


def test_citations_hydrated_deterministically():
    result = make(MockWebSearchProvider()).run(req())
    assert hydrate_handle("INT-1", result) == \
        "`[Internal: pricing_enterprise_Q4_2026.md §Pricing Guide > Enterprise Tier]`"
    assert hydrate_handle("WEB-1", result) == \
        "[news.example.com, 2026-12-01](https://news.example.com/acme-data-platform)"
    md = render_markdown(result)
    assert "INT-1" not in md and "WEB-1" not in md  # handles never leak into the brief body
    assert "`[Internal: battlecard_rivalco.md §RivalCo > Where We Win]`" in md


def test_hydration_edge_cases():
    chunk = RetrievedChunk(id="x", source_file="we`ird.md", section_header="", content="c", similarity=0.9)
    news = SearchResult(title="t", url="https://e.example.com/a_(b)", source_domain="e.example.com")
    result = make(MockWebSearchProvider(default=[news]), store=MockVectorStore(canned=[chunk])).run(req())
    assert hydrate_handle("INT-1", result) == "`[Internal: we'ird.md]`"
    assert hydrate_handle("WEB-1", result) == "[e.example.com, n.d.](https://e.example.com/a_%28b%29)"
    assert hydrate_handle("INT-99", result) == ""


def test_render_is_deterministic():
    a = render_markdown(make(MockWebSearchProvider()).run(req()), trace=True)
    b = render_markdown(make(MockWebSearchProvider()).run(req()), trace=True)
    assert a == b


def test_exec_vs_tech_rendering():
    exec_md = render_markdown(make(MockWebSearchProvider()).run(req(mode="exec")))
    tech_md = render_markdown(make(MockWebSearchProvider()).run(req(mode="tech")))
    assert "Executive (business value" in exec_md and "Internal Positioning & Pricing" in exec_md
    assert "Technical (architecture" in tech_md and "Recommended Technical Talking Points" in tech_md
    assert "Technical deep-dive" in tech_md and "Executive meeting" in exec_md
    assert SECTION_RE.findall(tech_md) == ["1", "2", "3", "4", "5", "6"]


@pytest.mark.parametrize(
    ("search", "kw", "note"),
    [(MockWebSearchProvider(results_by_days={2: []}), {}, "showing results from the last 30 days"),
     (MockWebSearchProvider(default=[]), {}, "No recent news found"),
     (FailingWebSearchProvider(), {}, "Web news unavailable"),
     (MockWebSearchProvider(), {"include_web": False}, "Web search skipped")],
)
def test_news_section_notes_per_status(search, kw, note):
    assert note in render_markdown(make(search).run(req(**kw)))


def test_trace_section_contents():
    canned = StrategicBrief(executive_summary="S", recent_news_signals=[
        {"text": "Fabricated", "citations": ["WEB-9"]}])
    md = render_markdown(make(MockWebSearchProvider(), llm=MockLLMProvider(canned)).run(req()), trace=True)
    trace = md.split("## Trace", 1)[1]
    assert "| rag | 5.0 |" in trace and "| **total** | 20.0 |" in trace
    assert 'Web query: `"Acme Corp" RivalCo`' in trace
    assert "| INT-1 |" in trace and "| WEB-2 |" in trace
    assert "WEB-9 (unknown handle)" in trace and "Est. cost $0.0000" in trace


def test_llm_text_cannot_inject_markdown_links_into_render():
    canned = StrategicBrief(executive_summary="Plain *bold* _x_ [y]", knowledge_gaps=["a|b"])
    md = render_markdown(make(None, llm=MockLLMProvider(canned)).run(req()))
    assert r"Plain \*bold\* \_x\_ \[y\]" in md and r"- a\|b" in md


# ============================================================================ JSON export


def test_json_export():
    result = make(MockWebSearchProvider(results_by_days={2: []})).run(req(context="secret"))
    data = json.loads(render_json(result))
    assert set(data) == {"request", "generated_at", "brief", "citations", "provenance"}
    assert data["generated_at"] == FIXED_TIME
    assert data["provenance"]["web_status"] == "fallback_30d"
    assert data["provenance"]["web_days_used"] == 30
    assert data["brief"]["internal_positioning_and_pricing"][0]["citations"] == ["INT-1"]
    int1, web1 = data["citations"]["INT-1"], data["citations"]["WEB-1"]
    assert int1["type"] == "internal" and int1["source_file"] == "pricing_enterprise_Q4_2026.md"
    assert web1["type"] == "web" and web1["url"].startswith("https://")
    assert web1["rendered"].startswith("[news.example.com, 2026-12-01](")
    StrategicBrief.model_validate(data["brief"])  # round-trips through the schema


def test_json_trace_and_dispatch():
    result = make(MockWebSearchProvider()).run(req())
    data = json.loads(render(result, fmt="json", trace=True))
    assert data["trace"]["telemetry"]["chunk_count"] == 4
    assert data["trace"]["web_query"] == '"Acme Corp" RivalCo'
    assert render(result, fmt="md") == render_markdown(result)
    with pytest.raises(ValueError):
        render(result, fmt="html")


def test_citation_section_label_shortens_merged_headers():
    from deal_prep.core.renderer import _section_label

    merged = 'Playbook > Objection 2: "Too long."; Objection 4: "[CloudNova / credits]"; Escalation'
    assert _section_label(merged) == 'Playbook > Objection 2: "Too long." (+2 more)'
    assert _section_label('Only [one] section') == "Only (one) section"
    assert _section_label("x" * 200).endswith("…") and len(_section_label("x" * 200)) == 80
    assert _section_label("   ") == ""
