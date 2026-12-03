"""Thin Streamlit UI for brief generation: `streamlit run src/deal_prep/ui/app.py`.

Presentation only. All pipeline work goes through `providers.factory`, `core.orchestrator.
BriefOrchestrator` and `core.renderer.render` -- exactly the path the CLI uses. This module never
imports vendor SDKs or `deal_prep.ingestion`, never touches the Supabase write key (brief config
uses the read-only publishable key), never writes to disk (exports are in-memory download
buttons), and never enables raw HTML rendering (CLAUDE.md guardrails 2, 3, 5, 7).
"""

from __future__ import annotations

import logging
import re

import streamlit as st
from pydantic import ValidationError

from deal_prep.config import DEFAULT_NEWS_DAYS, SIMILARITY_THRESHOLD, ConfigError, load_brief_config
from deal_prep.core.orchestrator import BriefOrchestrator
from deal_prep.core.renderer import MODE_LABEL, SECTION_TITLES, hydrate_handle, render
from deal_prep.models import (
    MAX_COMPANY_NAME,
    MAX_COMPETITOR,
    MAX_CONTEXT,
    MAX_INDUSTRY,
    BriefRequest,
    BriefResult,
    CitedPoint,
)
from deal_prep.providers.factory import build_brief_providers
from deal_prep.ui.auth import require_access

logger = logging.getLogger("deal_prep.ui")

RESULT_KEY = "brief_result"
EXPORTS_KEY = "brief_exports"
ERROR_KEY = "brief_error"

WEB_STATUS_LABEL = {
    "ok": "✅ ok",
    "fallback_30d": "⚠️ fallback_30d",
    "empty": "ℹ️ empty",
    "unavailable": "⛔ unavailable",
    "skipped": "⏭️ skipped",
}

# Characters that could create links, emphasis, HTML or LaTeX from LLM / user text in st.markdown.
_MD_ESCAPE = re.compile(r"([\\`*_\[\]<>|$#~])")
_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


# ----------------------------------------------------------------------------- helpers


def esc(text: str) -> str:
    return _MD_ESCAPE.sub(r"\\\1", text)


def slugify(text: str) -> str:
    return _SLUG_STRIP.sub("-", text.lower()).strip("-")[:60].strip("-") or "brief"


def build_exports(result: BriefResult, trace: bool) -> dict[str, str]:
    """In-memory export payloads via the canonical renderer (never written to disk)."""
    return {"md": render(result, fmt="md", trace=trace), "json": render(result, fmt="json", trace=trace)}


def friendly_validation_error(exc: ValidationError) -> str:
    labels = {"company_name": "Company name", "competitor": "Competitor", "industry": "Industry",
              "context": "Private context", "news_days": "News window"}
    parts = []
    for err in exc.errors():
        field = str(err.get("loc", ("input",))[0])
        parts.append(f"{labels.get(field, field)}: {err.get('msg', 'invalid value')}")
    return "Invalid input — " + "; ".join(parts)


def generate_brief(form: dict) -> BriefResult:
    """Validate the form, wire providers via the factory and run the shared orchestrator."""
    request = BriefRequest(
        company_name=form["company_name"],
        competitor=form["competitor"],
        industry=form["industry"],
        context=form["context"],
        mode=form["mode"],
        news_days=form["news_days"],
        include_web=not form["skip_web"],
    )
    config = load_brief_config(mock=form["mock"], require_web=request.include_web)
    providers = build_brief_providers(config, include_web=request.include_web)
    orchestrator = BriefOrchestrator(
        providers.embedder, providers.store, providers.llm, providers.search
    )
    return orchestrator.run(request)


def run_and_store(form: dict) -> None:
    """Error boundary: every failure becomes a short, secret-free message (no tracebacks)."""
    st.session_state.pop(RESULT_KEY, None)
    st.session_state.pop(ERROR_KEY, None)
    if not (form["company_name"] or "").strip():
        st.session_state[ERROR_KEY] = "Company name is required."
        return
    try:
        with st.spinner("Retrieving internal context, scanning news and synthesizing the brief..."):
            st.session_state[RESULT_KEY] = generate_brief(form)
    except ValidationError as exc:
        st.session_state[ERROR_KEY] = friendly_validation_error(exc)
    except ConfigError as exc:  # messages list variable NAMES only, never values
        st.session_state[ERROR_KEY] = f"Configuration error: {exc}"
    except ValueError:
        logger.warning("Brief generation failed with ValueError")
        st.session_state[ERROR_KEY] = (
            "The brief could not be generated from the provider response. Please try again."
        )
    except Exception as exc:  # never render exception text: it may carry environment details
        logger.error("Brief generation failed: %s", type(exc).__name__)
        st.session_state[ERROR_KEY] = (
            "Something went wrong while generating the brief. Please try again, "
            "or enable Mock Mode to check the app offline."
        )


# ----------------------------------------------------------------------------- views


def sidebar_form() -> tuple[dict | None, bool]:
    with st.sidebar:
        st.header("Brief request")
        with st.form("brief_form"):
            company_name = st.text_input(
                "Company Name *", max_chars=MAX_COMPANY_NAME, key="company_name",
                placeholder="e.g. Acme Corp",
            )
            competitor = st.text_input(
                "Competitor", max_chars=MAX_COMPETITOR, key="competitor",
                placeholder="e.g. CloudNova, DataSphere",
            )
            industry = st.text_input(
                "Industry", max_chars=MAX_INDUSTRY, key="industry", placeholder="e.g. Fintech"
            )
            context = st.text_area(
                "Private Context", max_chars=MAX_CONTEXT, key="context",
                placeholder="Meeting goals, stakeholders, deal stage...",
            )
            st.caption("🔒 Internal RAG only — never sent to web search.")
            mode = st.radio(
                "Mode", options=["exec", "tech"], key="mode", horizontal=True,
                format_func=lambda m: MODE_LABEL[m].split(" (")[0],
            )
            news_days = st.slider(
                "News Window (days)", min_value=1, max_value=30, value=DEFAULT_NEWS_DAYS,
                key="news_days",
            )
            skip_web = st.toggle("Skip Web Search", key="skip_web")
            mock = st.toggle("Mock Mode ($0 offline)", key="mock")
            submitted = st.form_submit_button("Generate brief", type="primary")
        include_trace = st.toggle("Include Trace in Exports", key="include_trace")

    form = None
    if submitted:
        form = {
            "company_name": company_name, "competitor": competitor, "industry": industry,
            "context": context, "mode": mode, "news_days": int(news_days),
            "skip_web": skip_web, "mock": mock,
        }
    return form, include_trace


def status_strip(result: BriefResult) -> None:
    t, web = result.telemetry, result.web
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Web news", WEB_STATUS_LABEL[web.status])
    c2.metric("Total latency", f"{t.total_latency_ms / 1000:.2f} s")
    c3.metric("Tokens", f"{t.prompt_tokens + t.completion_tokens + t.embedding_tokens:,}")
    c4.metric("Est. cost", f"${t.estimated_cost_usd:.4f}")

    if web.status == "fallback_30d":
        st.warning(
            f"No news in the last {web.days_requested} day(s); "
            f"showing results from the last {web.days_used} days."
        )
    elif web.status == "unavailable":
        st.warning("Web news is unavailable for this run; the brief uses internal sources only.")
    elif web.status == "empty":
        st.info("No recent news found for this company.")
    elif web.status == "skipped":
        st.info("Web search skipped; the brief uses internal sources only.")


def _cites(handles: list[str], result: BriefResult) -> str:
    rendered = [s for s in (hydrate_handle(h, result) for h in handles) if s]
    return (" " + " ".join(rendered)) if rendered else ""


def _points(points: list[CitedPoint], result: BriefResult, empty: str) -> None:
    if not points:
        st.caption(empty)
        return
    st.markdown("\n".join(f"- {esc(p.text)}{_cites(p.citations, result)}" for p in points))


def brief_view(result: BriefResult) -> None:
    req, b = result.request, result.brief
    titles = SECTION_TITLES[req.mode]
    st.title(f"Strategic Brief: {esc(req.company_name)}", anchor=False)
    meta = [f"Meeting focus: {MODE_LABEL[req.mode]}"]
    if req.competitor:
        meta.append(f"Competitor: {req.competitor}")
    if req.industry:
        meta.append(f"Industry: {req.industry}")
    meta.append(f"Date: {result.generated_at[:10]}")
    st.caption(esc(" · ".join(meta)))

    status_strip(result)

    st.subheader(f"1. {titles['summary']}", anchor=False)
    st.markdown(esc(b.executive_summary))

    st.subheader(f"2. {titles['internal']}", anchor=False)
    _points(b.internal_positioning_and_pricing, result,
            "No internal evidence met the relevance threshold.")

    st.subheader(f"3. {titles['news']}", anchor=False)
    _points(b.recent_news_signals, result, "No news signals.")

    st.subheader(f"4. {titles['objections']}", anchor=False)
    if b.objection_handling:
        st.markdown("\n".join(
            f"- **“{esc(o.objection)}”** → {esc(o.counter)}{_cites(o.citations, result)}"
            for o in b.objection_handling
        ))
    else:
        st.caption("No objections prepared.")

    st.subheader(f"5. {titles['talking']}", anchor=False)
    _points(b.recommended_talking_points, result, "No talking points generated.")

    st.subheader(f"6. {titles['gaps']}", anchor=False)
    if b.knowledge_gaps:
        st.warning("\n".join(f"- {esc(g)}" for g in b.knowledge_gaps), icon="🧩")
    else:
        st.success("No knowledge gaps identified.")


def export_buttons(result: BriefResult, exports: dict[str, str]) -> None:
    base = f"{slugify(result.request.company_name)}_{result.generated_at[:10]}"
    c1, c2 = st.columns(2)
    c1.download_button("⬇️ Download .md", data=exports["md"], file_name=f"{base}.md",
                       mime="text/markdown", key="download_md")
    c2.download_button("⬇️ Download .json", data=exports["json"], file_name=f"{base}.json",
                       mime="application/json", key="download_json")


def trace_expander(result: BriefResult) -> None:
    t, v, web = result.telemetry, result.validation, result.web
    with st.expander("Sources, Validation & Trace"):
        st.markdown(f"**Internal sources** (similarity ≥ {SIMILARITY_THRESHOLD})")
        if result.internal_sources:
            st.dataframe([
                {"handle": h, "file": c.source_file, "doc_type": c.doc_type,
                 "section": c.section_header, "similarity": round(c.similarity, 3)}
                for h, c in result.internal_sources.items()
            ], hide_index=True)
        else:
            st.caption("No internal chunks met the threshold.")

        st.markdown("**Web sources**")
        if result.web_sources:
            st.dataframe([
                {"handle": h, "title": r.title, "domain": r.source_domain,
                 "date": r.published_date or "n.d.", "url": r.url}
                for h, r in result.web_sources.items()
            ], hide_index=True)
        else:
            st.caption("No web sources used.")

        st.markdown("**Queries**")
        st.code(f"RAG query: {result.rag_query}\nWeb query: {web.query or 'n/a'} "
                f"(status {web.status}, days requested {web.days_requested}, "
                f"used {web.days_used})", language=None)
        if web.error:
            st.code(f"Web error: {web.error}", language=None)

        st.markdown("**Step latencies**")
        st.dataframe(
            [{"step": s, "latency_ms": round(ms, 1)} for s, ms in t.step_latency_ms.items()]
            + [{"step": "total", "latency_ms": round(t.total_latency_ms, 1)}],
            hide_index=True,
        )
        st.caption(
            f"Model: {t.llm_model or 'n/a'} · chunks {t.chunk_count} · web results "
            f"{t.web_result_count} · tokens: prompt {t.prompt_tokens}, completion "
            f"{t.completion_tokens}, embedding {t.embedding_tokens}"
        )

        st.markdown("**Validation report**")
        if v.dropped_handles or v.removed_points or v.sanitized_fields:
            lines = [f"- Dropped handle — {esc(d)}" for d in v.dropped_handles]
            lines += [f"- Removed point — {esc(p)}" for p in v.removed_points]
            lines.append(f"- Sanitized fields: {v.sanitized_fields}")
            st.markdown("\n".join(lines))
        else:
            st.caption("No citations or claims were removed by the validator.")


# ----------------------------------------------------------------------------- page


def main() -> None:
    st.set_page_config(page_title="Deal-Prep Copilot", page_icon="📋", layout="wide")
    if not require_access():
        st.stop()

    form, include_trace = sidebar_form()
    if form is not None:
        run_and_store(form)

    if st.session_state.get(ERROR_KEY):
        st.error(st.session_state[ERROR_KEY])

    result: BriefResult | None = st.session_state.get(RESULT_KEY)
    if result is None:
        st.session_state.pop(EXPORTS_KEY, None)
        if not st.session_state.get(ERROR_KEY):
            st.title("Deal-Prep Copilot", anchor=False)
            st.markdown(
                "Fill in the brief request in the sidebar to generate a 1-page, cited meeting "
                "brief from internal documents and recent public news."
            )
        return

    exports = build_exports(result, include_trace)
    st.session_state[EXPORTS_KEY] = exports
    brief_view(result)
    st.divider()
    export_buttons(result, exports)
    trace_expander(result)


main()
