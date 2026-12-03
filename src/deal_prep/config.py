"""Environment loading with fail-fast validation.

Two profiles keep Supabase keys split:
- `load_ingest_config()` needs the write-capable SUPABASE_SECRET_KEY.
- `load_brief_config()` needs only the read-only SUPABASE_PUBLISHABLE_KEY and never reads the secret key.

Error messages list missing variable NAMES only, never values.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from dotenv import find_dotenv, load_dotenv

# Retrieval / search constants (see CLAUDE.md guardrails 6 & 7).
SIMILARITY_THRESHOLD = 0.45
RAG_TOP_K = 8
EMBEDDING_DIMENSIONS = 1536
WEB_MAX_RESULTS = 5
WEB_TIMEOUT_SECONDS = 10.0
WEB_FALLBACK_DAYS = 30
DEFAULT_NEWS_DAYS = 2

DEFAULTS = {
    "LLM_PROVIDER": "openai",
    "OPENAI_MODEL": "gpt-6.2-sol",
    "EMBEDDING_PROVIDER": "openai",
    "EMBEDDING_MODEL": "text-embedding-3-small",
    "SEARCH_PROVIDER": "tavily",
}


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class IngestConfig:
    embedding_provider: str
    embedding_model: str
    supabase_url: str
    supabase_secret_key: str = field(repr=False)
    openai_api_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class BriefConfig:
    mock: bool
    llm_provider: str
    openai_model: str
    embedding_provider: str
    embedding_model: str
    search_provider: str
    supabase_url: str | None = None
    supabase_publishable_key: str | None = field(default=None, repr=False)
    openai_api_key: str | None = field(default=None, repr=False)
    tavily_api_key: str | None = field(default=None, repr=False)
    tavily_exclude_domains: tuple[str, ...] = ()


def _environment(env: Mapping[str, str] | None) -> Mapping[str, str]:
    if env is not None:
        return env
    # Resolve .env from the current working directory (not this file's location), so running from
    # another directory -- e.g. unit tests in a tmp dir -- never picks up the project's real keys.
    load_dotenv(find_dotenv(usecwd=True), override=True)
    return os.environ


def _get(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return DEFAULTS.get(name)
    value = value.strip()
    return value or DEFAULTS.get(name)


def normalize_supabase_url(url: str | None) -> str | None:
    """Accept the REST endpoint form (`https://x.supabase.co/rest/v1/`) and return the base URL."""
    if not url:
        return url
    url = url.strip().rstrip("/")
    if url.endswith("/rest/v1"):
        url = url[: -len("/rest/v1")]
    return url


def _require(env: Mapping[str, str], names: list[str], profile: str) -> None:
    missing = [n for n in names if not _get(env, n)]
    if missing:
        raise ConfigError(
            f"Missing required environment variable(s) for `{profile}`: "
            f"{', '.join(missing)}. Copy .env.example to .env and fill them in."
        )


def _provider_keys(provider: str, kind: str) -> list[str]:
    """Map a provider name to the env vars it needs. Add new providers here."""
    known = {
        "llm": {"openai": ["OPENAI_API_KEY"]},
        "embedding": {"openai": ["OPENAI_API_KEY"]},
        "search": {"tavily": ["TAVILY_API_KEY"]},
    }[kind]
    if provider not in known:
        raise ConfigError(
            f"Unsupported {kind} provider '{provider}'. Supported: {', '.join(sorted(known))}."
        )
    return known[provider]


def load_ingest_config(env: Mapping[str, str] | None = None) -> IngestConfig:
    """Config for `ingest`: requires the Supabase secret (write) key + embedding credentials."""
    env = _environment(env)
    embedding_provider = _get(env, "EMBEDDING_PROVIDER").lower()
    required = ["SUPABASE_URL", "SUPABASE_SECRET_KEY"]
    required += _provider_keys(embedding_provider, "embedding")
    _require(env, required, "ingest")
    return IngestConfig(
        embedding_provider=embedding_provider,
        embedding_model=_get(env, "EMBEDDING_MODEL"),
        supabase_url=normalize_supabase_url(_get(env, "SUPABASE_URL")),
        supabase_secret_key=_get(env, "SUPABASE_SECRET_KEY"),
        openai_api_key=_get(env, "OPENAI_API_KEY"),
    )


def load_brief_config(
    mock: bool = False,
    require_web: bool = True,
    env: Mapping[str, str] | None = None,
) -> BriefConfig:
    """Config for `brief`: read-only publishable key only. `mock=True` skips all external keys.

    `require_web=False` (e.g. `--no-web`) skips the search provider key.
    """
    env = _environment(env)
    llm_provider = _get(env, "LLM_PROVIDER").lower()
    embedding_provider = _get(env, "EMBEDDING_PROVIDER").lower()
    search_provider = _get(env, "SEARCH_PROVIDER").lower()

    if not mock:
        required = ["SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"]
        required += _provider_keys(llm_provider, "llm")
        required += _provider_keys(embedding_provider, "embedding")
        if require_web:
            required += _provider_keys(search_provider, "search")
        _require(env, list(dict.fromkeys(required)), "brief")

    return BriefConfig(
        mock=mock,
        llm_provider=llm_provider,
        openai_model=_get(env, "OPENAI_MODEL"),
        embedding_provider=embedding_provider,
        embedding_model=_get(env, "EMBEDDING_MODEL"),
        search_provider=search_provider,
        supabase_url=None if mock else normalize_supabase_url(_get(env, "SUPABASE_URL")),
        supabase_publishable_key=None if mock else _get(env, "SUPABASE_PUBLISHABLE_KEY"),
        openai_api_key=None if mock else _get(env, "OPENAI_API_KEY"),
        tavily_api_key=None if mock else _get(env, "TAVILY_API_KEY"),
        tavily_exclude_domains=tuple(
            d.strip() for d in (_get(env, "TAVILY_EXCLUDE_DOMAINS") or "").split(",") if d.strip()
        ),
    )


def get_app_access_key(env: Mapping[str, str] | None = None) -> str | None:
    """Optional Streamlit UI passcode (`APP_ACCESS_KEY`). Returns None when unset/blank."""
    env = _environment(env)
    value = (env.get("APP_ACCESS_KEY") or "").strip()
    return value or None
