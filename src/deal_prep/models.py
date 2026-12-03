"""Pydantic v2 schemas shared across ingestion, retrieval, search, synthesis and rendering."""

from __future__ import annotations

import html
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# --- Input bounds (CLAUDE.md guardrail 8) ---
MAX_COMPANY_NAME = 100
MAX_COMPETITOR = 80
MAX_INDUSTRY = 80
MAX_CONTEXT = 300
MAX_SNIPPET = 1500
MAX_TITLE = 300

DocType = Literal[
    "pricing", "battlecard", "proposal", "case_study", "playbook", "product_spec", "general"
]
DOC_TYPES: tuple[str, ...] = DocType.__args__
BriefMode = Literal["exec", "tech"]
WebStatus = Literal["ok", "fallback_30d", "empty", "unavailable", "skipped"]

INT_HANDLE_PATTERN = r"^INT-[1-9]\d*$"
WEB_HANDLE_PATTERN = r"^WEB-[1-9]\d*$"
HANDLE_PATTERN = r"^(INT|WEB)-[1-9]\d*$"

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_HTML_TAG = re.compile(r"<[^>]*>")
_WHITESPACE = re.compile(r"\s+")


def clean_text(value: str) -> str:
    """Replace control characters (incl. newlines) with spaces and collapse whitespace."""
    return _WHITESPACE.sub(" ", _CONTROL_CHARS.sub(" ", value)).strip()


def sanitize_web_text(value: str, limit: int) -> str:
    """Strip HTML tags + entities and control characters, then truncate to `limit` chars."""
    text = _HTML_TAG.sub(" ", html.unescape(value))  # unescape first so &lt;tag&gt; is stripped too
    return clean_text(text)[:limit]


def validate_handles(handles: list[str]) -> list[str]:
    """Ensure every citation is a well-formed INT-n or WEB-n handle."""
    for handle in handles:
        if not re.fullmatch(HANDLE_PATTERN, handle):
            raise ValueError(f"invalid citation handle {handle!r}; expected INT-n or WEB-n")
    return handles


class BriefRequest(BaseModel):
    """User-supplied brief parameters. Free-text fields are cleaned, then length-capped."""

    model_config = ConfigDict(str_strip_whitespace=True)

    company_name: str = Field(min_length=1, max_length=MAX_COMPANY_NAME)
    competitor: str | None = Field(default=None, max_length=MAX_COMPETITOR)
    industry: str | None = Field(default=None, max_length=MAX_INDUSTRY)
    context: str | None = Field(default=None, max_length=MAX_CONTEXT)
    mode: BriefMode = "exec"
    news_days: int = Field(default=2, ge=1, le=30)
    include_web: bool = True

    @field_validator("company_name", mode="before")
    @classmethod
    def _clean_required(cls, v: object) -> object:
        return clean_text(v) if isinstance(v, str) else v

    @field_validator("competitor", "industry", "context", mode="before")
    @classmethod
    def _clean_optional(cls, v: object) -> object:
        if isinstance(v, str):
            v = clean_text(v)
            return v or None
        return v


class DocumentChunk(BaseModel):
    """A chunk produced by ingestion, ready to embed and upsert."""

    id: str = Field(min_length=1)
    source_file: str = Field(min_length=1)
    doc_type: DocType = "general"
    section_header: str = ""
    content: str = Field(min_length=1)
    chunk_index: int = Field(ge=0)
    metadata: dict = Field(default_factory=dict)


class RetrievedChunk(BaseModel):
    """A chunk returned from vector search (similarity = 1 - cosine distance)."""

    id: str
    source_file: str
    doc_type: DocType = "general"
    section_header: str = ""
    content: str
    similarity: float = Field(ge=-1.0, le=1.0)
    metadata: dict = Field(default_factory=dict)


class SearchResult(BaseModel):
    """A sanitized web news hit. Title/snippet are HTML-stripped; snippet <= 1,500 chars."""

    title: str = Field(max_length=MAX_TITLE)
    url: str = Field(pattern=r"^https?://\S+$")
    source_domain: str
    published_date: str | None = None
    snippet: str = Field(default="", max_length=MAX_SNIPPET)
    score: float | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _sanitize_title(cls, v: object) -> object:
        return sanitize_web_text(v, MAX_TITLE) if isinstance(v, str) else v

    @field_validator("snippet", mode="before")
    @classmethod
    def _sanitize_snippet(cls, v: object) -> object:
        return sanitize_web_text(v, MAX_SNIPPET) if isinstance(v, str) else v


class WebSearchBundle(BaseModel):
    """Outcome of the web-search step, including fallback state."""

    status: WebStatus
    query: str = ""
    days_requested: int | None = None
    days_used: int | None = None
    results: list[SearchResult] = Field(default_factory=list)
    error: str | None = None


class CitedPoint(BaseModel):
    """A single claim plus the handle IDs (never URLs/filenames) that support it."""

    text: str = Field(min_length=1)
    citations: list[str] = Field(default_factory=list)

    @field_validator("citations")
    @classmethod
    def _handle_format(cls, v: list[str]) -> list[str]:
        return validate_handles(v)


class ObjectionCounter(BaseModel):
    objection: str = Field(min_length=1)
    counter: str = Field(min_length=1)
    citations: list[str] = Field(default_factory=list)

    @field_validator("citations")
    @classmethod
    def _handle_format(cls, v: list[str]) -> list[str]:
        return validate_handles(v)


class StrategicBrief(BaseModel):
    """LLM synthesis output. Handle-type rules per section are enforced by core/validator.py."""

    executive_summary: str = Field(min_length=1)
    internal_positioning_and_pricing: list[CitedPoint] = Field(default_factory=list)  # INT-* only
    recent_news_signals: list[CitedPoint] = Field(default_factory=list)  # WEB-* only
    objection_handling: list[ObjectionCounter] = Field(default_factory=list)
    recommended_talking_points: list[CitedPoint] = Field(default_factory=list)
    knowledge_gaps: list[str] = Field(default_factory=list)


class RunTelemetry(BaseModel):
    """Per-run trace: latencies, retrieval/search stats, token usage and estimated cost."""

    step_latency_ms: dict[str, float] = Field(default_factory=dict)
    chunk_count: int = Field(default=0, ge=0)
    web_status: WebStatus = "skipped"
    web_result_count: int = Field(default=0, ge=0)
    llm_model: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    embedding_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)

    @property
    def total_latency_ms(self) -> float:
        return sum(self.step_latency_ms.values())


class ValidationReport(BaseModel):
    """What core/validator.py removed from the raw LLM output (surfaced in --trace / JSON)."""

    dropped_handles: list[str] = Field(default_factory=list)  # "section: HANDLE (reason)"
    removed_points: list[str] = Field(default_factory=list)  # "section: claim text"
    sanitized_fields: int = Field(default=0, ge=0)  # LLM strings changed by markup stripping


class BriefResult(BaseModel):
    """Everything the renderer needs: request, validated brief, handle maps, web state, telemetry."""

    request: BriefRequest
    brief: StrategicBrief
    internal_sources: dict[str, RetrievedChunk] = Field(default_factory=dict)  # INT-n -> chunk
    web_sources: dict[str, SearchResult] = Field(default_factory=dict)  # WEB-n -> result
    web: WebSearchBundle
    rag_query: str = ""
    telemetry: RunTelemetry = Field(default_factory=RunTelemetry)
    validation: ValidationReport = Field(default_factory=ValidationReport)
    generated_at: str  # ISO-8601 UTC, supplied by the orchestrator's injectable clock
