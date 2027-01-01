"""Tavily web search. Called by the chat graph after the user said yes, never by the model."""

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from nexusmind.conversations.schemas import Citation

logger = logging.getLogger("nexusmind.rag.web_search")

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
MAX_RESULTS = 5
MAX_TEXT_CHARS = 2000  # the results are charged to the user quota
EXCERPT_CHARS = 280


class WebSearchError(Exception):
    """The search failed. The caller answers without the web."""


@dataclass(frozen=True)
class WebResult:
    title: str
    url: str
    text: str


def _is_https(url: str) -> bool:
    """The client shows the link as it is, so nothing else may get through."""
    if any(char.isspace() or not char.isprintable() for char in url):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme == "https" and bool(parsed.hostname)
    except ValueError:
        return False


def _result(item: dict[str, Any]) -> WebResult | None:
    url, text = (str(item.get(name) or "").strip() for name in ("url", "content"))
    if not text or not _is_https(url):
        return None
    title = " ".join(str(item.get("title") or url).split())
    return WebResult(title=title, url=url, text=text[:MAX_TEXT_CHARS])


class WebSearch:
    def __init__(self, http: httpx.AsyncClient, *, api_key: str, timeout: float) -> None:
        self._http = http
        self._api_key = api_key
        self._timeout = timeout

    async def search(self, query: str) -> list[WebResult]:
        """Up to 5 results, best first. No retry: the user is waiting."""
        try:
            response = await self._http.post(
                TAVILY_SEARCH_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"query": query, "search_depth": "basic", "max_results": MAX_RESULTS},
                timeout=self._timeout,
            )
            response.raise_for_status()
            items = response.json()["results"]
            results = [result for item in items if (result := _result(item)) is not None]
        except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError) as exc:
            # Type and status only: the body can repeat the search text.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
            logger.warning("Web search failed: %s %s", type(exc).__name__, status)
            raise WebSearchError() from exc
        logger.info("Web search: %d of %d results kept", len(results), len(items))
        return results


def web_citations_of(results: list[WebResult]) -> list[Citation]:
    """Citation 1 belongs to block `[W1]` of the prompt, and so on."""
    return [
        Citation(
            source_title=result.title,
            source_type="WEB",
            url=result.url,
            excerpt=result.text[:EXCERPT_CHARS],
        )
        for result in results
    ]
