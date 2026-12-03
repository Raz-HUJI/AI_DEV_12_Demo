"""Markdown parsing: doc_type detection from opening lines + header-aware chunking.

doc_type detection order (first match wins), aligned with the corpus in data/docs/:
  1. YAML-style frontmatter `doc_type:` / `type:`
  2. Opening H1 title wording, e.g. "# Competitive Battle Card: ...", "# Case Study: ...",
     "# Sales Playbook: ...", "# Product Spec Sheet: ...", "# NexaStream Pricing & Packaging ..."
  3. Doc ID prefix on the metadata line under the title ("**Doc ID:** BC-001 | ...")
  4. Filename wording (battlecard_*, casestudy_*, playbook_*, pricing_*, product_spec_*)
  5. "general"

Chunking: H1/H2/H3 sections become breadcrumb-labelled leaves; consecutive leaves are packed up to
~`max_tokens` (target 400–600). Oversized leaves are split on block boundaries (tables kept intact)
with ~10% overlap. Each chunk's content is prefixed with
`[Doc: <source_file> | Type: <doc_type> | Section: <section_header>]`.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field

from deal_prep.models import DOC_TYPES, DocType, DocumentChunk

DEFAULT_MAX_TOKENS = 600
DEFAULT_OVERLAP_RATIO = 0.10
CHARS_PER_TOKEN = 4  # cheap, dependency-free approximation

# Ordered: specific document genres before the broad pricing vocabulary.
_TYPE_RULES: list[tuple[DocType, re.Pattern[str]]] = [
    ("battlecard", re.compile(r"\bbattle\s*-?\s*cards?\b")),
    ("case_study", re.compile(r"\bcase\s*-?\s*stud(y|ies)\b")),
    ("playbook", re.compile(r"\bplaybooks?\b")),
    ("proposal", re.compile(r"\b(proposal|statement of work|sow|rfp response)\b")),
    ("product_spec", re.compile(r"\b(product\s*spec(ification)?s?|spec\s*sheets?|data\s*sheets?)\b")),
    ("pricing", re.compile(r"\b(pricing|price\s*list|rate\s*card|discount\w*|overage\w*)\b")),
]

_DOC_ID_PREFIXES: dict[str, DocType] = {
    "BC": "battlecard",
    "CS": "case_study",
    "PB": "playbook",
    "PR": "pricing",
    "PS": "product_spec",
}

_TYPE_ALIASES: dict[str, DocType] = {
    "battle_card": "battlecard",
    "casestudy": "case_study",
    "sales_playbook": "playbook",
    "spec": "product_spec",
    "spec_sheet": "product_spec",
    "product_spec_sheet": "product_spec",
    "datasheet": "product_spec",
    "price_list": "pricing",
    "pricing_guide": "pricing",
    "sow": "proposal",
}

_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_META_PAIR = re.compile(r"^\*\*(.+?):\*\*\s*(.*)$")


@dataclass(frozen=True)
class ParsedDocument:
    source_file: str
    doc_type: DocType
    detected_by: str  # frontmatter | title | doc_id | filename | default
    title: str
    metadata: dict[str, str]
    body: str


@dataclass
class _Leaf:
    label: str
    text: str
    sections: list[str] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.text)


# ----------------------------------------------------------------------------- helpers


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN)) if text else 0


def make_chunk_id(source_file: str, chunk_index: int) -> str:
    return hashlib.sha256(f"{source_file}::{chunk_index}".encode("utf-8")).hexdigest()


def _snake(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_")


def _normalize_type(value: str) -> DocType | None:
    key = _snake(value)
    if key in DOC_TYPES:
        return key  # type: ignore[return-value]
    return _TYPE_ALIASES.get(key)


def _match_rules(text: str) -> DocType | None:
    lowered = text.lower()
    for doc_type, pattern in _TYPE_RULES:
        if pattern.search(lowered):
            return doc_type
    return None


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text
    block, rest = text[4:end], text[end + 4 :]
    meta: dict[str, str] = {}
    for line in block.splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition(":")
            meta[_snake(key)] = value.strip().strip("'\"")
    return meta, rest.lstrip("\n")


def _first_h1(body: str) -> tuple[str, int]:
    """Return (title, line_index) of the first H1, or ("", -1)."""
    in_fence = False
    for i, line in enumerate(body.splitlines()):
        if _FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence and (m := _HEADING.match(line)) and len(m.group(1)) == 1:
            return m.group(2).strip(), i
    return "", -1


def _parse_meta_line(body: str, h1_index: int) -> dict[str, str]:
    """Parse the `**Key:** value | **Key:** value` line directly under the H1."""
    lines = body.splitlines()
    for line in lines[h1_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            continue
        if not (stripped.startswith("**") and ":**" in stripped):
            return {}
        meta: dict[str, str] = {}
        for part in stripped.split("|"):
            if m := _META_PAIR.match(part.strip()):
                meta[_snake(m.group(1))] = m.group(2).strip()
        return meta
    return {}


# ----------------------------------------------------------------------------- detection


def detect_doc_type(
    title: str, filename: str, frontmatter: dict[str, str] | None = None, doc_id: str = ""
) -> tuple[DocType, str]:
    """Return (doc_type, detected_by) following the documented precedence."""
    frontmatter = frontmatter or {}
    for key in ("doc_type", "type"):
        if key in frontmatter and (t := _normalize_type(frontmatter[key])):
            return t, "frontmatter"
    if title and (t := _match_rules(title)):
        return t, "title"
    if m := re.match(r"^\s*([A-Za-z]{2,3})-\d+", doc_id):
        if t := _DOC_ID_PREFIXES.get(m.group(1).upper()):
            return t, "doc_id"
    stem = re.sub(r"\.md$", "", filename.rsplit("/", 1)[-1], flags=re.IGNORECASE)
    if t := _match_rules(re.sub(r"[_\-.]+", " ", stem)):
        return t, "filename"
    return "general", "default"


def parse_document(text: str, source_file: str) -> ParsedDocument:
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    frontmatter, body = _split_frontmatter(text)
    title, h1_index = _first_h1(body)
    meta_line = _parse_meta_line(body, h1_index) if h1_index >= 0 else {}
    metadata = {**meta_line, **{k: v for k, v in frontmatter.items() if k not in ("doc_type", "type")}}
    doc_type, detected_by = detect_doc_type(
        title, source_file, frontmatter, metadata.get("doc_id", "")
    )
    return ParsedDocument(source_file, doc_type, detected_by, title, metadata, body)


# ----------------------------------------------------------------------------- chunking


def _sections(doc: ParsedDocument) -> list[_Leaf]:
    """Split body at H1–H3 headings into leaves labelled with their breadcrumb (sans H1)."""
    leaves: list[_Leaf] = []
    stack: list[str] = []
    cur_label = doc.title or "Introduction"
    cur_lines: list[str] = []
    carry: list[str] = []  # heading lines of sections with no body of their own
    in_fence = False

    def flush() -> None:
        nonlocal carry
        body_lines = [ln for ln in cur_lines if not _HEADING.match(ln)]
        if any(ln.strip() for ln in body_lines):
            text = "\n".join(carry + cur_lines).strip()
            leaves.append(_Leaf(label=cur_label, text=text, sections=[cur_label]))
            carry = []
        else:
            carry = carry + [ln for ln in cur_lines if ln.strip()]

    for line in doc.body.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            flush()
            level, heading = len(m.group(1)), m.group(2).strip()
            stack = (stack + [""] * 3)[: level - 1] + [heading]  # pad skipped levels
            crumbs = [c for c in stack[1:] if c] or [c for c in stack if c]
            cur_label = " > ".join(crumbs)
            cur_lines = [line]
        else:
            cur_lines.append(line)
    flush()
    if carry and leaves:  # trailing empty headings: attach to last leaf
        leaves[-1].text += "\n\n" + "\n".join(carry)
    return leaves


def _blocks(text: str) -> list[str]:
    """Split on blank lines, never inside fenced code; tables/lists stay as one block."""
    blocks, buf, in_fence = [], [], False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        if not line.strip() and not in_fence:
            if buf:
                blocks.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        blocks.append("\n".join(buf))
    return blocks


def _is_table(block: str) -> bool:
    lines = block.strip().splitlines()
    return len(lines) >= 2 and all(ln.strip().startswith("|") for ln in lines)


def _split_oversized(leaf: _Leaf, max_tokens: int, overlap_tokens: int) -> list[_Leaf]:
    blocks = _blocks(leaf.text)
    heading = blocks[0] if blocks and _HEADING.match(blocks[0].splitlines()[0]) else ""
    units: list[str] = []
    for block in blocks:
        if estimate_tokens(block) <= max_tokens or _is_table(block):
            units.append(block)  # tables are preserved intact even if large
        else:
            units.extend(_pack([ln for ln in block.splitlines() if ln], max_tokens, "\n"))

    pieces: list[list[str]] = []
    current: list[str] = []
    for unit in units:
        if current and estimate_tokens("\n\n".join(current + [unit])) > max_tokens:
            pieces.append(current)
            overlap: list[str] = []
            for prev in reversed(current):
                if prev == heading or estimate_tokens("\n\n".join([prev] + overlap)) > overlap_tokens:
                    break
                overlap.insert(0, prev)
            current = ([heading] if heading and unit != heading else []) + overlap
        current.append(unit)
    if current:
        pieces.append(current)
    return [_Leaf(label=leaf.label, text="\n\n".join(p), sections=[leaf.label]) for p in pieces]


def _pack(items: list[str], max_tokens: int, sep: str) -> list[str]:
    out, current = [], []
    for item in items:
        if current and estimate_tokens(sep.join(current + [item])) > max_tokens:
            out.append(sep.join(current))
            current = []
        current.append(item)
    if current:
        out.append(sep.join(current))
    return out


def chunk_document(
    doc: ParsedDocument,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_ratio: float = DEFAULT_OVERLAP_RATIO,
) -> list[DocumentChunk]:
    overlap_tokens = int(max_tokens * overlap_ratio)
    leaves: list[_Leaf] = []
    for leaf in _sections(doc):
        if leaf.tokens > max_tokens:
            leaves.extend(_split_oversized(leaf, max_tokens, overlap_tokens))
        else:
            leaves.append(leaf)

    groups: list[list[_Leaf]] = []
    current: list[_Leaf] = []
    for leaf in leaves:
        if current and sum(x.tokens for x in current) + leaf.tokens > max_tokens:
            groups.append(current)
            current = []
        current.append(leaf)
    if current:
        groups.append(current)

    chunks: list[DocumentChunk] = []
    for index, group in enumerate(groups):
        sections = list(dict.fromkeys(s for leaf in group for s in leaf.sections))
        # The H1 title preamble is already in metadata["title"]; keep it out of citations
        # unless it is the only thing in the chunk.
        named = [s for s in sections if s != doc.title] or sections
        section_header = "; ".join(named)
        body = "\n\n".join(leaf.text for leaf in group)
        prefix = f"[Doc: {doc.source_file} | Type: {doc.doc_type} | Section: {section_header}]"
        chunks.append(
            DocumentChunk(
                id=make_chunk_id(doc.source_file, index),
                source_file=doc.source_file,
                doc_type=doc.doc_type,
                section_header=section_header,
                content=f"{prefix}\n\n{body}",
                chunk_index=index,
                metadata={
                    "title": doc.title,
                    "sections": sections,
                    "token_estimate": estimate_tokens(body),
                    **doc.metadata,
                },
            )
        )
    return chunks


def parse_and_chunk(
    text: str,
    source_file: str,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    overlap_ratio: float = DEFAULT_OVERLAP_RATIO,
) -> tuple[ParsedDocument, list[DocumentChunk]]:
    doc = parse_document(text, source_file)
    return doc, chunk_document(doc, max_tokens, overlap_ratio)
