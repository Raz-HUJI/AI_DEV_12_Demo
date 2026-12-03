"""Citation handle verification + LLM-text sanitization (CLAUDE.md guardrails 5 & 6).

Rules applied to the raw LLM `StrategicBrief`:
- Every LLM string: strip Markdown links/images, HTML tags, bare URLs, inline handle tokens.
- Unknown (fabricated) handles are dropped everywhere.
- `internal_positioning_and_pricing` keeps INT-* only; `recent_news_signals` keeps WEB-* only.
- A point left with no valid citation in those two sections is removed and noted in
  `knowledge_gaps`. In objection handling / talking points, uncited advice is allowed, but a
  point whose citations were ALL invalid is removed (it claimed support it does not have).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from deal_prep.models import (
    CitedPoint,
    ObjectionCounter,
    StrategicBrief,
    ValidationReport,
)

_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
_HTML_TAG = re.compile(r"<[^>]*>")
_BARE_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
_HANDLE_GROUP = re.compile(r"[\[(]\s*(?:(?:INT|WEB)-\d+\s*[,;]?\s*)+[\])]")
_INLINE_HANDLE = re.compile(r"\b(?:INT|WEB)-\d+\b")
_EMPTY_BRACKETS = re.compile(r"\(\s*[,;]?\s*\)|\[\s*[,;]?\s*\]")
_SPACES = re.compile(r"[ \t]+")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([.,;:!?])")

MAX_GAP_CLAIM_CHARS = 120
EMPTY_SUMMARY = "Executive summary unavailable after citation validation; see Knowledge Gaps."


def strip_markup(text: str) -> str:
    """Remove Markdown links/images, HTML tags, bare URLs and inline handle tokens from LLM text."""
    out = _MD_IMAGE.sub(r"\1", text)
    out = _MD_LINK.sub(r"\1", out)
    out = _MD_REF_LINK.sub(r"\1", out)
    out = _HTML_TAG.sub(" ", out)
    out = _BARE_URL.sub("", out)
    out = _HANDLE_GROUP.sub("", out)
    out = _INLINE_HANDLE.sub("", out)  # citations are rendered from the list, never from prose
    out = _EMPTY_BRACKETS.sub("", out)
    out = out.replace("\r", " ").replace("\n", " ")
    out = _SPACE_BEFORE_PUNCT.sub(r"\1", _SPACES.sub(" ", out))
    return out.strip()


def _short(text: str) -> str:
    return text if len(text) <= MAX_GAP_CLAIM_CHARS else text[: MAX_GAP_CLAIM_CHARS - 1] + "…"


class _Ctx:
    def __init__(self, int_handles: Iterable[str], web_handles: Iterable[str]):
        self.int_handles = set(int_handles)
        self.web_handles = set(web_handles)
        self.report = ValidationReport()
        self.gaps: list[str] = []

    def clean(self, text: str) -> str:
        cleaned = strip_markup(text)
        if cleaned != text.strip():
            self.report.sanitized_fields += 1
        return cleaned

    def filter_handles(self, section: str, handles: list[str], allowed_prefixes: tuple[str, ...]) -> list[str]:
        kept: list[str] = []
        for h in handles:
            known = h in self.int_handles or h in self.web_handles
            if not known:
                self.report.dropped_handles.append(f"{section}: {h} (unknown handle)")
            elif not h.startswith(allowed_prefixes):
                self.report.dropped_handles.append(f"{section}: {h} (handle type not allowed here)")
            elif h not in kept:
                kept.append(h)
        return kept

    def remove(self, section: str, text: str, gap: str) -> None:
        self.report.removed_points.append(f"{section}: {_short(text)}")
        self.gaps.append(gap)


def _cited_points(
    ctx: _Ctx,
    section: str,
    points: list[CitedPoint],
    allowed: tuple[str, ...],
    require_citation: bool,
    gap_label: str,
) -> list[CitedPoint]:
    out: list[CitedPoint] = []
    for p in points:
        text = ctx.clean(p.text)
        if not text:
            continue
        kept = ctx.filter_handles(section, p.citations, allowed)
        lost_all = bool(p.citations) and not kept
        if (require_citation and not kept) or lost_all:
            ctx.remove(section, text, f"Unverified {gap_label} removed: \"{_short(text)}\"")
            continue
        out.append(CitedPoint(text=text, citations=kept))
    return out


def _objections(ctx: _Ctx, items: list[ObjectionCounter]) -> list[ObjectionCounter]:
    section = "objection_handling"
    out: list[ObjectionCounter] = []
    for o in items:
        objection, counter = ctx.clean(o.objection), ctx.clean(o.counter)
        if not objection or not counter:
            continue
        kept = ctx.filter_handles(section, o.citations, ("INT-", "WEB-"))
        if o.citations and not kept:
            ctx.remove(
                section, f"{objection} -> {counter}",
                f"Unverified objection counter removed: \"{_short(objection)}\"",
            )
            continue
        out.append(ObjectionCounter(objection=objection, counter=counter, citations=kept))
    return out


def validate_brief(
    brief: StrategicBrief,
    int_handles: Iterable[str],
    web_handles: Iterable[str],
) -> tuple[StrategicBrief, ValidationReport]:
    """Return a sanitized, citation-verified copy of `brief` plus a report of what was removed."""
    ctx = _Ctx(int_handles, web_handles)

    internal = _cited_points(
        ctx, "internal_positioning_and_pricing", brief.internal_positioning_and_pricing,
        ("INT-",), require_citation=True, gap_label="internal/commercial claim",
    )
    news = _cited_points(
        ctx, "recent_news_signals", brief.recent_news_signals,
        ("WEB-",), require_citation=True, gap_label="news claim",
    )
    objections = _objections(ctx, brief.objection_handling)
    talking = _cited_points(
        ctx, "recommended_talking_points", brief.recommended_talking_points,
        ("INT-", "WEB-"), require_citation=False, gap_label="talking point",
    )

    summary = ctx.clean(brief.executive_summary) or EMPTY_SUMMARY

    gaps: list[str] = []
    for g in [*(ctx.clean(g) for g in brief.knowledge_gaps), *ctx.gaps]:
        if g and g not in gaps:
            gaps.append(g)

    validated = StrategicBrief(
        executive_summary=summary,
        internal_positioning_and_pricing=internal,
        recent_news_signals=news,
        objection_handling=objections,
        recommended_talking_points=talking,
        knowledge_gaps=gaps,
    )
    return validated, ctx.report
