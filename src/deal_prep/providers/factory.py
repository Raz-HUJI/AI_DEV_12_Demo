"""Provider routing: `.env` provider names -> adapter instances (or offline mocks when `mock=True`).

To add a vendor: write an adapter satisfying `providers.interfaces`, add a branch below, and add its
required env vars to `config._provider_keys`. Vendor SDKs are imported lazily inside each adapter,
so `--mock` runs never import them.
"""

from __future__ import annotations

from dataclasses import dataclass

from deal_prep.config import BriefConfig, ConfigError, IngestConfig
from deal_prep.providers.interfaces import (
    EmbeddingProvider,
    LLMProvider,
    VectorStore,
    WebSearchProvider,
)


@dataclass
class BriefProviders:
    embedder: EmbeddingProvider
    store: VectorStore
    llm: LLMProvider
    search: WebSearchProvider | None


def _unsupported(kind: str, name: str) -> ConfigError:
    return ConfigError(f"Unsupported {kind} provider '{name}'.")


def make_embedder(provider: str, model: str, api_key: str | None) -> EmbeddingProvider:
    if provider == "openai":
        from deal_prep.providers.openai_embed import OpenAIEmbeddingProvider

        return OpenAIEmbeddingProvider(api_key=api_key, model=model)
    raise _unsupported("embedding", provider)


def make_llm(provider: str, model: str, api_key: str | None) -> LLMProvider:
    if provider == "openai":
        from deal_prep.providers.openai_llm import OpenAILLMProvider

        return OpenAILLMProvider(api_key=api_key, model=model)
    raise _unsupported("llm", provider)


def make_search(provider: str, api_key: str | None, exclude_domains=()) -> WebSearchProvider:
    if provider == "tavily":
        from deal_prep.providers.tavily_search import TavilySearchProvider

        return TavilySearchProvider(api_key=api_key, exclude_domains=list(exclude_domains))
    raise _unsupported("search", provider)


def build_brief_providers(config: BriefConfig, include_web: bool = True) -> BriefProviders:
    """Providers for `brief`. The vector store uses the read-only publishable key ONLY."""
    if config.mock:
        from deal_prep.providers.mocks import (
            MockEmbeddingProvider,
            MockLLMProvider,
            MockVectorStore,
            MockWebSearchProvider,
        )

        return BriefProviders(
            embedder=MockEmbeddingProvider(),
            store=MockVectorStore.with_demo_data(),
            llm=MockLLMProvider(),
            search=MockWebSearchProvider() if include_web else None,
        )

    from deal_prep.providers.supabase_store import SupabaseVectorStore

    return BriefProviders(
        embedder=make_embedder(config.embedding_provider, config.embedding_model, config.openai_api_key),
        store=SupabaseVectorStore(config.supabase_url, config.supabase_publishable_key, read_only=True),
        llm=make_llm(config.llm_provider, config.openai_model, config.openai_api_key),
        search=(
            make_search(config.search_provider, config.tavily_api_key, config.tavily_exclude_domains)
            if include_web
            else None
        ),
    )


def build_ingest_providers(config: IngestConfig) -> tuple[EmbeddingProvider, VectorStore]:
    """Providers for `ingest`. The vector store uses the write-capable secret key."""
    from deal_prep.providers.supabase_store import SupabaseVectorStore

    embedder = make_embedder(config.embedding_provider, config.embedding_model, config.openai_api_key)
    store = SupabaseVectorStore(config.supabase_url, config.supabase_secret_key, read_only=False)
    return embedder, store
