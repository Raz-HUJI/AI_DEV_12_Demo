"""Phase 2: doc_type detection, header-aware chunking, deterministic IDs, dry-run + mock ingestion."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from deal_prep.ingestion.parser import (
    chunk_document,
    detect_doc_type,
    estimate_tokens,
    make_chunk_id,
    parse_and_chunk,
    parse_document,
)
from deal_prep.ingestion.pipeline import (
    IngestionError,
    format_report,
    ingest_directory,
    load_chunks,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "docs"
REAL_DOCS = ROOT / "data" / "docs"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- detection


@pytest.mark.parametrize(
    ("title", "expected"),
    [  # Opening H1 wording used by the real corpus in data/docs/
        ("Competitive Battle Card: CloudNova Analytics", "battlecard"),
        ("Case Study: Apex Financial Group", "case_study"),
        ("Sales Playbook: Objection Handling (Cost & Implementation)", "playbook"),
        ("Sales Playbook: Selling Implementation Confidence with FastTrack 45", "playbook"),
        ("NexaStream Pricing & Packaging Guide: Q4 2026", "pricing"),
        ("NexaStream API Usage Limits & Overage Policy (2026)", "pricing"),
        ("Volume Discounting & Approval Matrix (FY2026)", "pricing"),
        ("Product Spec Sheet: NexaStream Pulse (Real-Time Dashboards)", "product_spec"),
        ("Proposal: Acme Corp Platform Expansion", "proposal"),
    ],
)
def test_detect_from_opening_title(title, expected):
    assert detect_doc_type(title, "unknown.md") == (expected, "title")


@pytest.mark.parametrize(
    ("doc_id", "expected"),
    [("BC-001", "battlecard"), ("CS-004", "case_study"), ("PB-2", "playbook"),
     ("PR-003", "pricing"), ("PS-001", "product_spec")],
)
def test_detect_falls_back_to_doc_id_prefix(doc_id, expected):
    assert detect_doc_type("Quarterly Notes", "x.md", doc_id=doc_id) == (expected, "doc_id")


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("battlecard_x.md", "battlecard"), ("casestudy_y.md", "case_study"),
     ("playbook_z.md", "playbook"), ("pricing_api_usage_limits_2026.md", "pricing"),
     ("product_spec_realtime_dashboard.md", "product_spec"), ("acme-proposal.md", "proposal"),
     ("random_notes.md", "general")],
)
def test_detect_falls_back_to_filename(filename, expected):
    method = "default" if expected == "general" else "filename"
    assert detect_doc_type("", filename) == (expected, method)


def test_frontmatter_overrides_title_and_is_stripped():
    doc = parse_document(_fixture("proposal_frontmatter.md"), "proposal_frontmatter.md")
    assert (doc.doc_type, doc.detected_by) == ("proposal", "frontmatter")
    assert doc.title == "Acme Corp Renewal"
    assert doc.metadata["account"] == "Acme Corp"
    assert "doc_type:" not in doc.body


def test_invalid_frontmatter_type_falls_through():
    text = "---\ndoc_type: memo\n---\n# Case Study: Foo\n\nBody."
    assert parse_document(text, "x.md").doc_type == "case_study"


@pytest.mark.parametrize(
    ("name", "doc_type", "detected_by"),
    [("battlecard_rivalco.md", "battlecard", "title"),
     ("pricing_discount_matrix.md", "pricing", "title"),
     ("product_spec_h3.md", "product_spec", "title"),
     ("proposal_frontmatter.md", "proposal", "frontmatter"),
     ("notes_misc.md", "general", "default")],
)
def test_fixture_classification(name, doc_type, detected_by):
    doc = parse_document(_fixture(name), name)
    assert (doc.doc_type, doc.detected_by) == (doc_type, detected_by)


def test_metadata_line_parsed():
    doc = parse_document(_fixture("battlecard_rivalco.md"), "battlecard_rivalco.md")
    assert doc.metadata == {
        "doc_id": "BC-009",
        "owner": "Competitive Intelligence",
        "last_updated": "November 3, 2026",
        "classification": "Internal Only",
    }


def test_crlf_and_bom_handled():
    text = "﻿# Case Study: Foo\r\n\r\n## Results\r\n\r\nUp 40%.\r\n"
    doc, chunks = parse_and_chunk(text, "foo.md")
    assert doc.doc_type == "case_study"
    assert "\r" not in chunks[0].content


# ----------------------------------------------------------------------------- chunking


def test_chunk_prefix_and_fields():
    _, chunks = parse_and_chunk(_fixture("battlecard_rivalco.md"), "battlecard_rivalco.md")
    assert len(chunks) == 1  # small doc packs into one chunk
    c = chunks[0]
    assert c.content.startswith(
        "[Doc: battlecard_rivalco.md | Type: battlecard | "
        "Section: Competitor Snapshot; Pricing Comparison; Proof Points]\n\n"
    )
    assert c.section_header == "Competitor Snapshot; Pricing Comparison; Proof Points"
    assert c.metadata["title"] == "Competitive Battle Card: RivalCo"
    assert c.metadata["doc_id"] == "BC-009"
    assert "**Doc ID:** BC-009" in c.content  # header metadata line kept for grounding


def test_h3_breadcrumbs_and_empty_parent_heading_carried():
    _, chunks = parse_and_chunk(_fixture("product_spec_h3.md"), "product_spec_h3.md", max_tokens=40)
    headers = [c.section_header for c in chunks]
    joined = " | ".join(headers)
    assert "Featured Integrations > Snowflake" in joined
    assert "Featured Integrations > Salesforce" in joined
    snowflake = next(c for c in chunks if "Featured Integrations > Snowflake" in c.section_header)
    assert "## Featured Integrations" in snowflake.content  # empty H2 heading kept for context


def test_heading_inside_code_fence_not_split():
    _, chunks = parse_and_chunk(_fixture("product_spec_h3.md"), "product_spec_h3.md", max_tokens=40)
    sec = next(c for c in chunks if "Security Architecture" in c.section_header)
    assert "# not a heading" in sec.content
    assert all("not a heading" not in c.section_header for c in chunks)


def test_sections_packed_up_to_max_tokens():
    sections = "\n\n".join(f"## Section {i}\n\n" + ("word " * 160) for i in range(6))  # ~200 tok each
    _, chunks = parse_and_chunk(f"# Case Study: Big\n\n{sections}", "big.md", max_tokens=600)
    assert len(chunks) == 3
    for c in chunks:
        assert c.metadata["token_estimate"] <= 600
        assert c.section_header.count(";") == 1  # two sections per chunk


def test_oversized_section_split_with_overlap():
    paras = [f"Paragraph {i}. " + ("detail " * 40) for i in range(12)]  # ~75 tok each
    text = "# Sales Playbook: Long\n\n## Talk Track\n\n" + "\n\n".join(paras)
    _, chunks = parse_and_chunk(text, "long.md", max_tokens=300, overlap_ratio=0.3)
    assert len(chunks) > 1
    assert all(c.section_header == "Talk Track" for c in chunks[1:])
    assert all("## Talk Track" in c.content for c in chunks)  # heading repeated on continuations
    for prev, nxt in zip(chunks, chunks[1:]):
        last_para = prev.content.split("\n\n")[-1]
        assert last_para in nxt.content  # ~overlap carried forward


def test_large_table_kept_intact():
    rows = "\n".join(f"| row {i} | {'x' * 40} |" for i in range(60))
    table = "| A | B |\n|---|---|\n" + rows
    text = f"# NexaStream Pricing Guide\n\n## Rate Card\n\nIntro line.\n\n{table}\n\nFooter note."
    _, chunks = parse_and_chunk(text, "p.md", max_tokens=200)
    holders = [c for c in chunks if "| row 0 |" in c.content]
    assert len(holders) == 1 and "| row 59 |" in holders[0].content


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


# ----------------------------------------------------------------------------- deterministic ids


def test_chunk_ids_are_sha256_of_source_and_index():
    _, chunks = parse_and_chunk(_fixture("product_spec_h3.md"), "product_spec_h3.md", max_tokens=40)
    for c in chunks:
        assert c.id == hashlib.sha256(f"product_spec_h3.md::{c.chunk_index}".encode()).hexdigest()
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert len({c.id for c in chunks}) == len(chunks)


def test_chunking_is_deterministic():
    text = _fixture("battlecard_rivalco.md")
    a = [c.model_dump() for c in parse_and_chunk(text, "b.md")[1]]
    b = [c.model_dump() for c in parse_and_chunk(text, "b.md")[1]]
    assert a == b
    assert make_chunk_id("b.md", 0) != make_chunk_id("c.md", 0)


def test_chunk_document_on_empty_body():
    assert chunk_document(parse_document("", "empty.md")) == []


# ----------------------------------------------------------------------------- pipeline


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self, dimensions: int = 4, wrong_dims: bool = False, fail: bool = False):
        self.dimensions = dimensions
        self.wrong_dims = wrong_dims
        self.fail = fail
        self.calls: list[int] = []

    def embed(self, texts):
        if self.fail:
            raise RuntimeError("embedding API down")
        self.calls.append(len(texts))
        n = self.dimensions + (1 if self.wrong_dims else 0)
        return [[float(len(t) % 7)] * n for t in texts]


class FakeStore:
    def __init__(self):
        self.rows: dict[str, tuple] = {}
        self.log: list[str] = []

    def upsert(self, chunks, embeddings):
        for c, e in zip(chunks, embeddings, strict=True):
            self.rows[c.id] = (c, list(e))
        self.log.append(f"upsert:{len(chunks)}")
        return len(chunks)

    def delete_by_source(self, source_file):
        doomed = [k for k, (c, _) in self.rows.items() if c.source_file == source_file]
        for k in doomed:
            del self.rows[k]
        self.log.append(f"delete:{source_file}")
        return len(doomed)

    def clear(self):
        self.rows.clear()
        self.log.append("clear")

    def search(self, query_embedding, threshold, top_k, doc_type=None):
        return []


def test_dry_run_needs_no_providers_and_reports_files():
    report = ingest_directory(FIXTURES, dry_run=True)
    names = [f.source_file for f in report.files]
    assert names == sorted(names) and len(names) == 5
    assert report.chunks_written == 0
    out = format_report(report)
    assert "DRY RUN" in out and "battlecard_rivalco.md" in out and "frontmatter" in out


def test_real_mode_requires_providers():
    with pytest.raises(IngestionError):
        ingest_directory(FIXTURES)


def test_missing_dir_raises():
    with pytest.raises(IngestionError, match="not found"):
        ingest_directory(ROOT / "no_such_dir", dry_run=True)


def test_mock_ingest_per_file_replace_is_idempotent():
    embedder, store = FakeEmbedder(), FakeStore()
    first = ingest_directory(FIXTURES, embedder, store, batch_size=2)
    assert first.chunks_written == first.total_chunks == len(store.rows)
    assert all(len(v) == 4 for _, v in store.rows.values())
    assert max(embedder.calls) <= 2  # batched

    ids_before = set(store.rows)
    second = ingest_directory(FIXTURES, embedder, store)
    assert set(store.rows) == ids_before  # same deterministic ids, no duplicates
    assert second.chunks_deleted == first.total_chunks
    assert "clear" not in store.log
    assert sum(1 for e in store.log if e.startswith("delete:")) == 10  # 5 files x 2 runs


def test_mock_ingest_removes_stale_chunks_when_file_shrinks(tmp_path):
    long = "# Case Study: Foo\n\n" + "\n\n".join(f"## S{i}\n\n" + "w " * 400 for i in range(4))
    (tmp_path / "foo.md").write_text(long, encoding="utf-8")
    store = FakeStore()
    ingest_directory(tmp_path, FakeEmbedder(), store)
    assert len(store.rows) > 1
    (tmp_path / "foo.md").write_text("# Case Study: Foo\n\n## S0\n\nshort", encoding="utf-8")
    ingest_directory(tmp_path, FakeEmbedder(), store)
    assert len(store.rows) == 1


def test_mock_ingest_rebuild_clears_once():
    store = FakeStore()
    report = ingest_directory(FIXTURES, FakeEmbedder(), store, rebuild=True)
    assert store.log[0] == "clear" and store.log.count("clear") == 1
    assert not any(e.startswith("delete:") for e in store.log)
    assert report.chunks_written == len(store.rows)


def test_embedding_failure_leaves_store_untouched():
    store = FakeStore()
    ingest_directory(FIXTURES, FakeEmbedder(), store)
    before = dict(store.rows)
    with pytest.raises(RuntimeError):
        ingest_directory(FIXTURES, FakeEmbedder(fail=True), store, rebuild=True)
    assert store.rows == before


def test_dimension_mismatch_raises():
    with pytest.raises(IngestionError, match="dimension"):
        ingest_directory(FIXTURES, FakeEmbedder(wrong_dims=True), FakeStore())


def test_pipeline_depends_only_on_interfaces():
    src = (ROOT / "src" / "deal_prep" / "ingestion" / "pipeline.py").read_text(encoding="utf-8")
    for banned in ("openai", "supabase", "tavily"):
        assert f"import {banned}" not in src and f"from {banned}" not in src


# ----------------------------------------------------------------------------- real corpus


@pytest.mark.skipif(not any(REAL_DOCS.glob("*.md")), reason="no docs in data/docs")
def test_real_corpus_every_file_classified_from_opening_line():
    prefix_map = {"battlecard": "battlecard", "casestudy": "case_study", "playbook": "playbook",
                  "pricing": "pricing", "product": "product_spec"}
    for summary, chunks in load_chunks(REAL_DOCS):
        assert summary.detected_by in ("frontmatter", "title"), summary.source_file
        expected = prefix_map.get(summary.source_file.split("_")[0])
        if expected:
            assert summary.doc_type == expected, summary.source_file
        assert chunks and all(c.metadata["token_estimate"] <= 600 for c in chunks)
