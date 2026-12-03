"""Deterministic Markdown / JSON rendering of a validated `BriefResult`.

The LLM only ever emits handle IDs; this module is the single place where handles become
human-readable citations:
- INT-n -> `[Internal: {source_file} §{section_header}]`
- WEB-n -> [{source_domain}, {published_date}]({url})

Output depends only on the `BriefResult` (no clocks, no randomness), so identical inputs render
byte-identical briefs.
"""

from __future__ import annotations

import json
import re

from deal_prep.models import BriefResult, CitedPoint, ObjectionCounter

MODE_LABEL = {"exec": "Executive (business value, pricing, risk)",
              "tech": "Technical (architecture, integrations, security)"}

SECTION_TITLES = {
    "exec": {
        "summary": "Executive Summary",
        "internal": "Internal Positioning & Pricing",
        "news": "Recent News Signals",
        "objections": "Objection Handling",
        "talking": "Recommended Talking Points",
        "gaps": "Knowledge Gaps",
    },
    "tech": {
        "summary": "Executive Summary",
        "internal": "Technical Positioning & Commercial Fit",
        "news": "Recent News Signals",
        "objections": "Technical Objection Handling",
        "talking": "Recommended Technical Talking Points",
        "gaps": "Knowledge Gaps & Open Technical Questions",
    },
}

WEB_STATUS_NOTE = {
    "ok": None,
    "fallback_30d": "_No news in the last {req} day(s); showing results from the last {used} days._",
    "empty": "_No recent news found for this company._",
    "unavailable": "_Web news unavailable for this run; brief generated from internal sources only._",
    "skipped": "_Web search skipped (`--no-web`); brief generated from internal sources only._",
}

_MD_ESCAPE = re.compile(r"([\\`*_\[\]<>|])")


def _md(text: str) -> str:
    """Escape characters that could create links/HTML/emphasis from validated LLM text."""
    return _MD_ESCAPE.sub(r"\\\1", text)


def _code_safe(text: str) -> str:
    return text.replace("`", "'").replace("\n", " ").strip()


def _url_safe(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")


MAX_SECTION_LABEL = 80


def _section_label(header: str) -> str:
    """Short, bracket-free section label for a citation.

    Chunks that merge several small sections carry a "; "-joined header; cite the first section and
    count the rest, so one citation never balloons into a paragraph.
    """
    parts = [p.strip() for p in _code_safe(header).split("; ") if p.strip()]
    if not parts:
        return ""
    label = parts[0].replace("[", "(").replace("]", ")")
    if len(label) > MAX_SECTION_LABEL:
        label = label[: MAX_SECTION_LABEL - 1].rstrip() + "…"
    if len(parts) > 1:
        label += f" (+{len(parts) - 1} more)"
    return label


def hydrate_handle(handle: str, result: BriefResult) -> str:
    """Turn one validated handle into its deterministic citation string."""
    if handle in result.internal_sources:
        c = result.internal_sources[handle]
        label = _section_label(c.section_header)
        section = f" §{label}" if label else ""
        return f"`[Internal: {_code_safe(c.source_file)}{section}]`"
    if handle in result.web_sources:
        r = result.web_sources[handle]
        date = (r.published_date or "n.d.").strip()[:10] or "n.d."
        label = f"{r.source_domain}, {date}".replace("[", "(").replace("]", ")")
        return f"[{label}]({_url_safe(r.url)})"
    return ""  # unreachable after validation; never render an unknown handle


def _cites(handles: list[str], result: BriefResult) -> str:
    rendered = [s for s in (hydrate_handle(h, result) for h in handles) if s]
    return (" " + " ".join(rendered)) if rendered else ""


def _points(points: list[CitedPoint], result: BriefResult, empty: str) -> list[str]:
    if not points:
        return [empty]
    return [f"- {_md(p.text)}{_cites(p.citations, result)}" for p in points]


def _objections(items: list[ObjectionCounter], result: BriefResult) -> list[str]:
    if not items:
        return ["_No objections prepared._"]
    return [
        f"- **“{_md(o.objection)}”** → {_md(o.counter)}{_cites(o.citations, result)}"
        for o in items
    ]


def _news_note(result: BriefResult) -> str | None:
    tmpl = WEB_STATUS_NOTE[result.web.status]
    if tmpl is None:
        return None
    return tmpl.format(req=result.web.days_requested, used=result.web.days_used)


def _provenance(result: BriefResult) -> list[str]:
    t, w = result.telemetry, result.web
    files = sorted({c.source_file for c in result.internal_sources.values()})
    domains = sorted({r.source_domain for r in result.web_sources.values()})
    window = f", {w.days_used}-day window" if w.days_used else ""
    return [
        "---",
        "**Provenance**",
        f"- Internal: {len(result.internal_sources)} chunk(s) at similarity ≥ 0.45"
        + (f" from {', '.join(f'`{_code_safe(f)}`' for f in files)}" if files else ""),
        f"- Web: status `{w.status}`{window}, {len(result.web_sources)} result(s)"
        + (f" from {', '.join(domains)}" if domains else ""),
        f"- Model: `{t.llm_model or 'n/a'}` · Generated {result.generated_at} · "
        "Citations hydrated deterministically from handle IDs.",
    ]


def _trace(result: BriefResult) -> list[str]:
    t, v = result.telemetry, result.validation
    lines = ["", "## Trace", "", "| Step | Latency (ms) |", "|---|---:|"]
    lines += [f"| {step} | {ms:.1f} |" for step, ms in t.step_latency_ms.items()]
    lines += [f"| **total** | {t.total_latency_ms:.1f} |", ""]
    lines += [
        f"- RAG query: `{_code_safe(result.rag_query)}`",
        f"- Web query: `{_code_safe(result.web.query) or 'n/a'}` "
        f"(status `{result.web.status}`, days requested {result.web.days_requested}, "
        f"used {result.web.days_used})",
        f"- Chunks: {t.chunk_count} · Web results: {t.web_result_count}",
        f"- Tokens: prompt {t.prompt_tokens}, completion {t.completion_tokens}, "
        f"embedding {t.embedding_tokens} · Est. cost ${t.estimated_cost_usd:.4f}",
    ]
    if result.web.error:
        lines.append(f"- Web error: `{_code_safe(result.web.error)}`")
    lines += ["", "| Handle | Source | Detail |", "|---|---|---|"]
    for h, c in result.internal_sources.items():
        lines.append(f"| {h} | `{_code_safe(c.source_file)}` | "
                     f"{_md(c.section_header) or '-'} (sim {c.similarity:.2f}) |")
    for h, r in result.web_sources.items():
        lines.append(f"| {h} | {r.source_domain} | {_md(r.title)} ({r.published_date or 'n.d.'}) |")
    if v.dropped_handles or v.removed_points:
        lines += ["", "**Validator actions**"]
        lines += [f"- Dropped handle — {_md(d)}" for d in v.dropped_handles]
        lines += [f"- Removed point — {_md(p)}" for p in v.removed_points]
    return lines


def render_markdown(result: BriefResult, trace: bool = False) -> str:
    req, b = result.request, result.brief
    titles = SECTION_TITLES[req.mode]
    meta = [f"**Meeting focus:** {MODE_LABEL[req.mode]}"]
    if req.competitor:
        meta.append(f"**Competitor:** {_md(req.competitor)}")
    if req.industry:
        meta.append(f"**Industry:** {_md(req.industry)}")
    meta.append(f"**Date:** {result.generated_at[:10]}")

    lines = [f"# Strategic Brief: {_md(req.company_name)}", "", " · ".join(meta), ""]
    lines += [f"## 1. {titles['summary']}", "", _md(b.executive_summary), ""]
    lines += [f"## 2. {titles['internal']}", ""]
    lines += _points(b.internal_positioning_and_pricing, result,
                     "_No internal evidence met the relevance threshold._")
    lines += ["", f"## 3. {titles['news']}", ""]
    note = _news_note(result)
    if note:
        lines.append(note)
    if b.recent_news_signals or not note:
        lines += _points(b.recent_news_signals, result, "_No news signals._")
    lines += ["", f"## 4. {titles['objections']}", ""]
    lines += _objections(b.objection_handling, result)
    lines += ["", f"## 5. {titles['talking']}", ""]
    lines += _points(b.recommended_talking_points, result, "_No talking points generated._")
    lines += ["", f"## 6. {titles['gaps']}", ""]
    lines += [f"- {_md(g)}" for g in b.knowledge_gaps] or ["_None identified._"]
    lines += [""] + _provenance(result)
    if trace:
        lines += _trace(result)
    return "\n".join(lines).rstrip() + "\n"


def _citation_record(handle: str, result: BriefResult) -> dict:
    if handle in result.internal_sources:
        c = result.internal_sources[handle]
        return {"handle": handle, "type": "internal", "source_file": c.source_file,
                "section_header": c.section_header, "doc_type": c.doc_type,
                "similarity": round(c.similarity, 4), "rendered": hydrate_handle(handle, result)}
    r = result.web_sources[handle]
    return {"handle": handle, "type": "web", "url": r.url, "source_domain": r.source_domain,
            "published_date": r.published_date, "title": r.title,
            "rendered": hydrate_handle(handle, result)}


def render_json(result: BriefResult, trace: bool = False) -> str:
    """Structured export: brief with handles + a hydrated citation index + provenance."""
    handles = [*result.internal_sources, *result.web_sources]
    payload = {
        "request": result.request.model_dump(),
        "generated_at": result.generated_at,
        "brief": result.brief.model_dump(),
        "citations": {h: _citation_record(h, result) for h in handles},
        "provenance": {
            "web_status": result.web.status,
            "web_days_requested": result.web.days_requested,
            "web_days_used": result.web.days_used,
            "internal_chunk_count": len(result.internal_sources),
            "web_result_count": len(result.web_sources),
            "llm_model": result.telemetry.llm_model,
        },
    }
    if trace:
        payload["trace"] = {
            "rag_query": result.rag_query,
            "web_query": result.web.query,
            "web_error": result.web.error,
            "telemetry": result.telemetry.model_dump(),
            "total_latency_ms": result.telemetry.total_latency_ms,
            "validation": result.validation.model_dump(),
        }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def render(result: BriefResult, fmt: str = "md", trace: bool = False) -> str:
    if fmt == "json":
        return render_json(result, trace=trace)
    if fmt == "md":
        return render_markdown(result, trace=trace)
    raise ValueError(f"Unsupported format {fmt!r}; expected 'md' or 'json'")
