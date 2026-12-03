"""Tavily news search adapter.

- `topic="news"`, `days`, `max_results<=5`, 10s timeout.
- Exactly 1 retry on HTTP 429 or 5xx; anything else (or a second failure) raises `WebSearchError`
  so the orchestrator degrades to `status="unavailable"`.
- Results are sanitized by `SearchResult` (HTML/control chars stripped, snippet <= 1,500 chars).
- Undated hits are dropped: Tavily's news topic can mix in undated non-news items (its own
  `tavily.com/knowledge/...` profile pages, social posts) that cannot be shown to fall inside the
  requested window. Dropping them lets a junk-only response trigger the 30-day fallback / `empty`.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

from deal_prep.config import WEB_MAX_RESULTS, WEB_TIMEOUT_SECONDS
from deal_prep.models import MAX_SNIPPET, SearchResult, sanitize_web_text
from deal_prep.providers.interfaces import WebSearchError

RETRY_BACKOFF_SECONDS = 1.0


def extract_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize_date(value: object) -> str | None:
    """Tavily returns RFC-2822 or ISO dates; render as YYYY-MM-DD (unparseable -> cleaned text)."""
    text = sanitize_web_text(str(value or ""), 40)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return text


def _status_code(exc: Exception) -> int | None:
    """HTTP status of a failed Tavily call, if known (429 -> UsageLimitExceededError)."""
    if type(exc).__name__ == "UsageLimitExceededError":
        return 429
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


def _is_retryable(exc: Exception) -> bool:
    code = _status_code(exc)
    return code is not None and (code == 429 or 500 <= code <= 599)


def _describe(exc: Exception) -> str:
    code = _status_code(exc)
    if type(exc).__name__ == "TimeoutError":
        return f"Tavily request timed out after {WEB_TIMEOUT_SECONDS:g}s"
    if code:
        return f"Tavily request failed with HTTP {code}"
    return f"Tavily request failed ({type(exc).__name__})"


class TavilySearchProvider:
    """Satisfies `WebSearchProvider`. Pass `client` / `sleep` to inject fakes in tests."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        exclude_domains: Sequence[str] | None = None,
        timeout: float = WEB_TIMEOUT_SECONDS,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if client is None:
            from tavily import TavilyClient

            client = TavilyClient(api_key=api_key)
        self._client = client
        self.exclude_domains = [d.strip() for d in (exclude_domains or []) if d.strip()]
        self.timeout = timeout
        self._sleep = sleep

    def _request(self, query: str, days: int, max_results: int) -> dict:
        kwargs: dict[str, Any] = {
            "query": query,
            "topic": "news",
            "days": days,
            "max_results": max_results,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
            "timeout": self.timeout,
        }
        if self.exclude_domains:
            kwargs["exclude_domains"] = self.exclude_domains
        return self._client.search(**kwargs)

    def search_news(self, query: str, days: int, max_results: int = WEB_MAX_RESULTS) -> list[SearchResult]:
        max_results = max(1, min(int(max_results), WEB_MAX_RESULTS))
        try:
            payload = self._request(query, days, max_results)
        except Exception as exc:
            if not _is_retryable(exc):
                raise WebSearchError(_describe(exc)) from exc
            self._sleep(RETRY_BACKOFF_SECONDS)
            try:
                payload = self._request(query, days, max_results)
            except Exception as retry_exc:
                raise WebSearchError(_describe(retry_exc) + " (after 1 retry)") from retry_exc

        return self._parse(payload, max_results)

    @staticmethod
    def _parse(payload: Any, max_results: int) -> list[SearchResult]:
        if not isinstance(payload, dict):
            raise WebSearchError("Tavily returned an unexpected payload")
        results: list[SearchResult] = []
        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            domain = extract_domain(url)
            if not url.lower().startswith(("http://", "https://")) or not domain:
                continue
            snippet = sanitize_web_text(str(item.get("content") or ""), MAX_SNIPPET)
            title = str(item.get("title") or "").strip() or domain
            published = normalize_date(item.get("published_date"))
            if not published:
                continue  # undated -> not verifiably within the news window
            score = item.get("score")
            try:
                results.append(
                    SearchResult(
                        title=title,
                        url=url,
                        source_domain=domain,
                        published_date=published,
                        snippet=snippet,
                        score=float(score) if isinstance(score, (int, float)) else None,
                    )
                )
            except ValueError:
                continue  # malformed hit (e.g. whitespace in URL): skip, never pass it through
            if len(results) >= max_results:
                break
        return results
