"""Phase 4: provider adapters (fake SDK clients, zero network) + factory routing + argparse CLI."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from deal_prep import cli
from deal_prep.config import BriefConfig, ConfigError, IngestConfig
from deal_prep.models import DocumentChunk, StrategicBrief
from deal_prep.providers import factory
from deal_prep.providers.interfaces import (
    EmbeddingProvider,
    LLMProvider,
    ProviderError,
    VectorStore,
    WebSearchError,
    WebSearchProvider,
)
from deal_prep.providers.mocks import MockLLMProvider, MockVectorStore, MockWebSearchProvider
from deal_prep.providers.openai_embed import OpenAIEmbeddingProvider
from deal_prep.providers.openai_llm import OpenAILLMProvider
from deal_prep.providers.supabase_store import SupabaseVectorStore
from deal_prep.providers.tavily_search import (
    TavilySearchProvider,
    extract_domain,
    normalize_date,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DOCS = ROOT / "tests" / "fixtures" / "docs"


# ============================================================================ OpenAI embeddings


class FakeEmbeddings:
    def __init__(self, dims: int = 4, reverse: bool = False) -> None:
        self.dims, self.reverse, self.calls = dims, reverse, []

    def create(self, model, input):
        self.calls.append({"model": model, "input": list(input)})
        data = [SimpleNamespace(index=i, embedding=[float(i)] * self.dims) for i in range(len(input))]
        if self.reverse:
            data.reverse()
        return SimpleNamespace(data=data, usage=SimpleNamespace(total_tokens=3 * len(input)))


def _embed_client(**kw):
    fake = FakeEmbeddings(**kw)
    return SimpleNamespace(embeddings=fake), fake


def test_openai_embed_batches_and_preserves_order():
    client, fake = _embed_client(dims=4, reverse=True)
    emb = OpenAIEmbeddingProvider(model="text-embedding-3-small", dimensions=4, batch_size=2, client=client)
    vectors = emb.embed(["a", "b", "c", "", "e"])

    assert [len(c["input"]) for c in fake.calls] == [2, 2, 1]
    assert all(c["model"] == "text-embedding-3-small" for c in fake.calls)
    assert fake.calls[1]["input"] == ["c", " "]  # empty input replaced, position preserved
    assert [v[0] for v in vectors] == [0.0, 1.0, 0.0, 1.0, 0.0]  # sorted by index within batch
    assert emb.total_tokens == 15
    assert isinstance(emb, EmbeddingProvider)


def test_openai_embed_rejects_wrong_dimensions():
    client, _ = _embed_client(dims=3)
    emb = OpenAIEmbeddingProvider(dimensions=1536, client=client)
    with pytest.raises(ProviderError, match="dimension mismatch"):
        emb.embed(["x"])


def test_openai_embed_wraps_sdk_errors_without_details():
    class Boom:
        def create(self, **_):
            raise RuntimeError("Incorrect API key provided: sk-secret-123456")

    emb = OpenAIEmbeddingProvider(dimensions=4, client=SimpleNamespace(embeddings=Boom()))
    with pytest.raises(ProviderError) as info:
        emb.embed(["x"])
    assert "sk-secret" not in str(info.value)
    assert "RuntimeError" in str(info.value)


# ============================================================================ OpenAI LLM


def _brief() -> StrategicBrief:
    return StrategicBrief(executive_summary="Summary.", knowledge_gaps=["gap"])


class FakeCompletions:
    def __init__(self, message, usage=(120, 45), model="gpt-6.2-sol-2026-11-01", exc=None):
        self.message, self.usage, self.model, self.exc, self.calls = message, usage, model, exc, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return SimpleNamespace(
            model=self.model,
            choices=[SimpleNamespace(message=self.message)],
            usage=SimpleNamespace(prompt_tokens=self.usage[0], completion_tokens=self.usage[1]),
        )


def _llm(fake: FakeCompletions) -> OpenAILLMProvider:
    client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    return OpenAILLMProvider(model="gpt-6.2-sol", client=client)


def test_openai_llm_structured_call_and_token_usage():
    fake = FakeCompletions(SimpleNamespace(parsed=_brief(), refusal=None))
    llm = _llm(fake)
    resp = llm.generate_structured("SYS", "USER", StrategicBrief)

    call = fake.calls[0]
    assert call["model"] == "gpt-6.2-sol"
    assert call["response_format"] is StrategicBrief
    assert call["messages"] == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "USER"},
    ]
    assert isinstance(resp.data, StrategicBrief)
    assert (resp.prompt_tokens, resp.completion_tokens) == (120, 45)
    assert resp.model == "gpt-6.2-sol-2026-11-01"
    assert isinstance(llm, LLMProvider)


def test_openai_llm_refusal_and_missing_output_raise():
    with pytest.raises(ProviderError, match="refused"):
        _llm(FakeCompletions(SimpleNamespace(parsed=None, refusal="no"))).generate_structured(
            "s", "u", StrategicBrief)
    with pytest.raises(ProviderError, match="no structured output"):
        _llm(FakeCompletions(SimpleNamespace(parsed=None, refusal=None))).generate_structured(
            "s", "u", StrategicBrief)


def test_openai_llm_schema_mismatch_and_sdk_errors_are_wrapped():
    try:
        StrategicBrief.model_validate({"executive_summary": ""})
    except ValidationError as exc:
        verr = exc
    with pytest.raises(ProviderError, match="did not match the StrategicBrief schema"):
        _llm(FakeCompletions(None, exc=verr)).generate_structured("s", "u", StrategicBrief)
    with pytest.raises(ProviderError, match="TimeoutError"):
        _llm(FakeCompletions(None, exc=TimeoutError("slow"))).generate_structured("s", "u", StrategicBrief)


# ============================================================================ Supabase


class FakeQuery:
    def __init__(self, client, table):
        self.client, self.op = client, {"table": table}

    def upsert(self, rows, on_conflict=None):
        self.op.update(kind="upsert", rows=rows, on_conflict=on_conflict)
        return self

    def delete(self):
        self.op["kind"] = "delete"
        return self

    def eq(self, col, val):
        self.op["filter"] = ("eq", col, val)
        return self

    def neq(self, col, val):
        self.op["filter"] = ("neq", col, val)
        return self

    def execute(self):
        self.client.ops.append(self.op)
        if self.client.exc:
            raise self.client.exc
        return SimpleNamespace(data=self.client.data)


class FakeSupabase:
    def __init__(self, data=None, exc=None):
        self.data, self.exc, self.ops, self.rpc_calls = data or [], exc, [], []

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, fn, params):
        self.rpc_calls.append((fn, params))
        client = self

        class _Exec:
            def execute(self_inner):
                if client.exc:
                    raise client.exc
                return SimpleNamespace(data=client.data)

        return _Exec()


def _chunk(i: int, source: str = "pricing.md") -> DocumentChunk:
    return DocumentChunk(id=f"id-{i}", source_file=source, doc_type="pricing",
                         section_header="Tiers", content=f"chunk {i}", chunk_index=i,
                         metadata={"token_estimate": 5})


def test_supabase_search_calls_match_documents_rpc_with_exact_payload():
    rows = [
        {"id": "b", "source_file": "x.md", "doc_type": "battlecard", "section_header": "Win",
         "content": "c2", "metadata": {}, "similarity": 0.70},
        {"id": "a", "source_file": "y.md", "doc_type": "weird_type", "section_header": None,
         "content": "c1", "metadata": None, "similarity": 0.91},
        {"id": "z", "source_file": "z.md", "doc_type": "general", "section_header": "",
         "content": "low", "metadata": {}, "similarity": 0.20},  # below threshold: dropped
    ]
    fake = FakeSupabase(data=rows)
    store = SupabaseVectorStore(client=fake, read_only=True)
    hits = store.search([0.1, 0.2], threshold=0.45, top_k=8, doc_type="pricing")

    fn, params = fake.rpc_calls[0]
    assert fn == "match_documents"
    assert params == {"query_embedding": [0.1, 0.2], "match_threshold": 0.45,
                      "match_count": 8, "filter_doc_type": "pricing"}
    assert [h.id for h in hits] == ["a", "b"]
    assert hits[0].doc_type == "general" and hits[0].section_header == ""
    assert isinstance(store, VectorStore)


def test_supabase_read_only_store_refuses_writes():
    fake = FakeSupabase()
    store = SupabaseVectorStore(client=fake, read_only=True)
    for call in (lambda: store.upsert([_chunk(0)], [[0.1]]),
                 lambda: store.delete_by_source("pricing.md"),
                 store.clear):
        with pytest.raises(ProviderError, match="read-only"):
            call()
    assert fake.ops == []


def test_supabase_write_methods_payloads(monkeypatch):
    monkeypatch.setattr("deal_prep.providers.supabase_store.UPSERT_BATCH", 2)
    fake = FakeSupabase(data=[{"id": "old-1"}, {"id": "old-2"}])
    store = SupabaseVectorStore(client=fake, read_only=False)

    chunks = [_chunk(i) for i in range(3)]
    assert store.upsert(chunks, [[1, 2], [3, 4], [5, 6]]) == 3
    upserts = [op for op in fake.ops if op["kind"] == "upsert"]
    assert [len(op["rows"]) for op in upserts] == [2, 1]
    row = upserts[0]["rows"][0]
    assert upserts[0]["table"] == "documents" and upserts[0]["on_conflict"] == "id"
    assert row["embedding"] == [1.0, 2.0]
    assert row["metadata"] == {"token_estimate": 5, "chunk_index": 0}
    assert set(row) == {"id", "source_file", "doc_type", "section_header", "content",
                        "metadata", "embedding"}

    assert store.delete_by_source("pricing.md") == 2
    assert fake.ops[-1]["filter"] == ("eq", "source_file", "pricing.md")
    store.clear()
    assert fake.ops[-1]["kind"] == "delete" and fake.ops[-1]["filter"] == ("neq", "id", "")


def test_supabase_errors_are_wrapped():
    store = SupabaseVectorStore(client=FakeSupabase(exc=RuntimeError("relation missing")))
    with pytest.raises(ProviderError, match="match_documents RPC failed"):
        store.search([0.0], 0.45, 8)
    with pytest.raises(ProviderError, match="chunks but"):
        SupabaseVectorStore(client=FakeSupabase(), read_only=False).upsert([_chunk(0)], [])


# ============================================================================ Tavily


class HTTPStatusError(Exception):
    def __init__(self, code: int):
        super().__init__(f"{code} Server Error for url: https://api.tavily.com/search")
        self.response = SimpleNamespace(status_code=code)


class UsageLimitExceededError(Exception):  # name matches tavily.errors (429)
    pass


class TimeoutError_(Exception):
    pass


TimeoutError_.__name__ = "TimeoutError"  # name matches tavily.errors.TimeoutError


def _tavily_payload(n: int = 2) -> dict:
    return {"results": [
        {"title": f"<b>Acme</b> news {i}", "url": f"https://www.news{i}.example.com/a?i={i}",
         "content": "Line\x00one <script>x</script>" + "y" * 2000,
         "published_date": "Mon, 30 Nov 2026 10:00:00 GMT", "score": 0.9 - i / 10}
        for i in range(n)
    ]}


class FakeTavily:
    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _tavily(outcomes, **kw):
    fake, sleeps = FakeTavily(outcomes), []
    return TavilySearchProvider(client=fake, sleep=sleeps.append, **kw), fake, sleeps


def test_tavily_request_params_and_sanitized_results():
    provider, fake, sleeps = _tavily([_tavily_payload(2)], exclude_domains=["spam.com", " "])
    results = provider.search_news("Acme Corp news", days=2, max_results=5)

    call = fake.calls[0]
    assert call["topic"] == "news" and call["days"] == 2 and call["max_results"] == 5
    assert call["timeout"] == 10.0 and call["query"] == "Acme Corp news"
    assert call["exclude_domains"] == ["spam.com"]
    assert call["include_raw_content"] is False
    assert sleeps == []

    r = results[0]
    assert r.source_domain == "news0.example.com"
    assert r.title == "Acme news 0"
    assert len(r.snippet) == 1500 and "<script>" not in r.snippet and "\x00" not in r.snippet
    assert r.published_date == "2026-11-30"
    assert isinstance(provider, WebSearchProvider)


def test_tavily_caps_max_results_and_skips_bad_urls():
    payload = {"results": [{"url": "javascript:alert(1)", "title": "x"},
                           {"url": "https://ok.example.com/1", "title": "ok", "content": "c",
                            "published_date": "2026-11-30"}]}
    provider, fake, _ = _tavily([payload])
    results = provider.search_news("q", days=2, max_results=50)
    assert fake.calls[0]["max_results"] == 5
    assert [r.url for r in results] == ["https://ok.example.com/1"]


def test_tavily_drops_undated_hits():
    payload = {"results": [
        {"url": "https://tavily.com/knowledge/company/x", "title": "Acme", "content": "profile"},
        {"url": "https://social.example.com/p/1", "title": "post", "published_date": ""},
        {"url": "https://news.example.com/a", "title": "news", "published_date": "2026-12-01T09:00:00Z"},
    ]}
    provider, _, _ = _tavily([payload])
    assert [r.url for r in provider.search_news("q", days=2)] == ["https://news.example.com/a"]


@pytest.mark.parametrize("first_error", [UsageLimitExceededError("limit"), HTTPStatusError(503)])
def test_tavily_retries_once_on_429_and_5xx(first_error):
    provider, fake, sleeps = _tavily([first_error, _tavily_payload(1)])
    results = provider.search_news("q", days=2)
    assert len(fake.calls) == 2 and len(sleeps) == 1 and len(results) == 1


def test_tavily_gives_up_after_one_retry():
    provider, fake, _ = _tavily([HTTPStatusError(500), HTTPStatusError(502)])
    with pytest.raises(WebSearchError, match="HTTP 502.*after 1 retry"):
        provider.search_news("q", days=2)
    assert len(fake.calls) == 2


@pytest.mark.parametrize("error", [HTTPStatusError(401), HTTPStatusError(400), TimeoutError_("t")])
def test_tavily_does_not_retry_other_errors(error):
    provider, fake, sleeps = _tavily([error])
    with pytest.raises(WebSearchError) as info:
        provider.search_news("q", days=2)
    assert len(fake.calls) == 1 and sleeps == []
    if isinstance(error, TimeoutError_):
        assert "timed out after 10s" in str(info.value)


def test_tavily_helpers():
    assert extract_domain("https://WWW.Reuters.com/x") == "reuters.com"
    assert normalize_date("2026-11-30T08:00:00Z") == "2026-11-30"
    assert normalize_date("Tue, 01 Dec 2026 23:00:00 GMT") == "2026-12-01"
    assert normalize_date(None) is None
    assert normalize_date("last week") == "last week"


# ============================================================================ factory


def _brief_config(mock: bool) -> BriefConfig:
    return BriefConfig(
        mock=mock, llm_provider="openai", openai_model="gpt-6.2-sol", embedding_provider="openai",
        embedding_model="text-embedding-3-small", search_provider="tavily",
        supabase_url=None if mock else "https://proj.supabase.co",
        supabase_publishable_key=None if mock else "publishable-key",
        openai_api_key=None if mock else "sk-test", tavily_api_key=None if mock else "tvly-test",
        tavily_exclude_domains=("spam.com",),
    )


def test_factory_mock_mode_returns_offline_mocks():
    p = factory.build_brief_providers(_brief_config(mock=True))
    assert isinstance(p.store, MockVectorStore) and isinstance(p.llm, MockLLMProvider)
    assert isinstance(p.search, MockWebSearchProvider)
    assert factory.build_brief_providers(_brief_config(mock=True), include_web=False).search is None


def test_factory_live_brief_uses_publishable_key_read_only(monkeypatch):
    created = {}

    def fake_create_client(url, key):
        created.update(url=url, key=key)
        return FakeSupabase()

    monkeypatch.setattr("supabase.create_client", fake_create_client)
    monkeypatch.setattr("tavily.TavilyClient", lambda api_key=None: SimpleNamespace(key=api_key))
    p = factory.build_brief_providers(_brief_config(mock=False))

    assert created == {"url": "https://proj.supabase.co", "key": "publishable-key"}
    assert isinstance(p.store, SupabaseVectorStore) and p.store.read_only is True
    assert isinstance(p.llm, OpenAILLMProvider) and p.llm.model == "gpt-6.2-sol"
    assert isinstance(p.embedder, OpenAIEmbeddingProvider)
    assert isinstance(p.search, TavilySearchProvider) and p.search.exclude_domains == ["spam.com"]


def test_factory_ingest_uses_secret_key(monkeypatch):
    created = {}
    monkeypatch.setattr("supabase.create_client",
                        lambda url, key: created.update(url=url, key=key) or FakeSupabase())
    cfg = IngestConfig(embedding_provider="openai", embedding_model="text-embedding-3-small",
                       supabase_url="https://proj.supabase.co", supabase_secret_key="secret-key",
                       openai_api_key="sk-test")
    _, store = factory.build_ingest_providers(cfg)
    assert created["key"] == "secret-key" and store.read_only is False


def test_factory_rejects_unknown_provider():
    with pytest.raises(ConfigError, match="Unsupported llm provider 'acme'"):
        factory.make_llm("acme", "m", None)


# ============================================================================ CLI


@pytest.fixture
def in_tmp(tmp_path, monkeypatch):
    """Run the CLI from an empty dir (no .env picked up, outputs/ written under tmp)."""
    monkeypatch.chdir(tmp_path)
    for var in ("OPENAI_API_KEY", "TAVILY_API_KEY", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY",
                "SUPABASE_SECRET_KEY"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def test_parser_defaults_and_choices():
    args = cli.build_parser().parse_args(["brief", "Acme"])
    assert (args.mode, args.news_days, args.fmt, args.no_web, args.mock, args.trace) == (
        "exec", 2, "md", False, False, False)
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["brief", "Acme", "--mode", "sales"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([])


def test_slugify():
    assert cli.slugify("Acme Corp") == "acme-corp"
    assert cli.slugify("  Ü&*  ") == "brief"
    assert cli.slugify("AT&T / Mobility, Inc.") == "at-t-mobility-inc"


def test_cli_mock_brief_prints_saves_and_logs_telemetry(in_tmp, capsys):
    code = cli.main(["brief", "Acme Corp", "--competitor", "RivalCo", "--mock", "--trace"])
    out, err = capsys.readouterr()

    assert code == 0
    files = list((in_tmp / "outputs").glob("acme-corp_*.md"))
    assert len(files) == 1
    assert files[0].read_text(encoding="utf-8") == out
    assert "Acme Corp" in out and "[Internal:" in out
    assert "Done in" in err and "web: ok" in err and "est. cost: $" in err
    assert "Traceback" not in err


def test_cli_json_format_custom_output_and_no_web(in_tmp, capsys):
    target = in_tmp / "custom" / "brief.json"
    code = cli.main(["brief", "Acme", "--mock", "--no-web", "--format", "json",
                     "--output", str(target)])
    out, err = capsys.readouterr()
    assert code == 0
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert json.loads(out) == payload
    assert "web: skipped" in err
    assert not (in_tmp / "outputs").exists()


def test_cli_input_bounds_are_clean_usage_errors(in_tmp, capsys):
    code = cli.main(["brief", "A" * 101, "--mock"])
    _, err = capsys.readouterr()
    assert code == 2
    assert err.startswith("error: Invalid input") and "company_name" in err
    assert "Traceback" not in err
    assert cli.main(["brief", "Acme", "--mock", "--news-days", "45"]) == 2


def test_cli_live_brief_without_keys_fails_fast(in_tmp, capsys):
    code = cli.main(["brief", "Acme"])
    _, err = capsys.readouterr()
    assert code == 2
    assert "Missing required environment variable" in err and "SUPABASE_PUBLISHABLE_KEY" in err
    assert "SUPABASE_SECRET_KEY" not in err  # brief never asks for the write key


def test_cli_unexpected_errors_are_one_line_and_redacted(in_tmp, capsys, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-very-secret-value")

    def boom(*_a, **_k):
        raise RuntimeError("upstream said: bad key sk-very-secret-value\nline two")

    monkeypatch.setattr("deal_prep.core.orchestrator.BriefOrchestrator.run", boom)
    code = cli.main(["brief", "Acme", "--mock"])
    _, err = capsys.readouterr()
    assert code == 1
    assert "sk-very-secret-value" not in err and "***" in err
    assert err.count("\n") == 2  # progress line + single error line
    assert "Traceback" not in err


def test_cli_ingest_dry_run_needs_no_keys(in_tmp, capsys):
    code = cli.main(["ingest", str(FIXTURE_DOCS), "--dry-run"])
    out, err = capsys.readouterr()
    assert code == 0
    assert "DRY RUN" in out and "battlecard_rivalco.md" in out
    assert "Ingest complete" in err


def test_cli_ingest_missing_dir_and_missing_keys(in_tmp, capsys):
    assert cli.main(["ingest", str(in_tmp / "nope"), "--dry-run"]) == 1
    assert "Docs directory not found" in capsys.readouterr().err
    assert cli.main(["ingest", str(FIXTURE_DOCS)]) == 2
    assert "SUPABASE_SECRET_KEY" in capsys.readouterr().err


def test_cli_ingest_live_path_uses_factory(in_tmp, capsys, monkeypatch):
    from deal_prep.providers.mocks import MockEmbeddingProvider

    store = MockVectorStore()
    monkeypatch.setattr("deal_prep.cli.load_ingest_config", lambda: SimpleNamespace(
        embedding_model="mock-embedding"))
    monkeypatch.setattr("deal_prep.providers.factory.build_ingest_providers",
                        lambda cfg: (MockEmbeddingProvider(), store))
    code = cli.main(["ingest", str(FIXTURE_DOCS), "--rebuild"])
    out, _ = capsys.readouterr()
    assert code == 0 and "REBUILD" in out
    assert len(store.rows) > 0
