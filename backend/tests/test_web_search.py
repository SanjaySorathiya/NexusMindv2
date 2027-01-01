"""Tavily client. The HTTP calls go to a fake transport, no network."""

import json
import logging
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from nexusmind.rag.web_search import (
    MAX_TEXT_CHARS,
    WebResult,
    WebSearch,
    WebSearchError,
    web_citations_of,
)

Handler = Callable[[httpx.Request], httpx.Response]


def _search(handler: Handler) -> WebSearch:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return WebSearch(http, api_key="tavily-secret", timeout=5)


def _results(*results: dict[str, Any]) -> Handler:
    return lambda _: httpx.Response(200, json={"results": list(results)})


async def test_only_the_search_text_is_sent() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        found = {"title": " DNS ", "url": "https://a.example/x", "content": " About DNS. "}
        return httpx.Response(200, json={"results": [found]})

    assert await _search(handler).search("what is dns") == [
        WebResult("DNS", "https://a.example/x", "About DNS.")
    ]
    assert str(requests[0].url) == "https://api.tavily.com/search"
    assert requests[0].headers["authorization"] == "Bearer tavily-secret"
    assert json.loads(requests[0].content) == {
        "query": "what is dns",
        "search_depth": "basic",
        "max_results": 5,
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://a.example",
        "javascript:alert(1)",
        "https://",
        "https://[broken",
        "https://a.example/x\ny",
        "",
        None,
    ],
)
async def test_a_result_without_a_good_https_link_is_left_out(url: str | None) -> None:
    good = {"title": "Good", "url": "HTTPS://b.example", "content": "text"}
    found = await _search(_results({"title": "Bad", "url": url, "content": "t"}, good)).search("q")
    assert [r.title for r in found] == ["Good"]


async def test_odd_results_are_cleaned() -> None:
    url = "https://a.example"
    found = await _search(
        _results(
            {"title": None, "url": url, "content": "x" * 9000},
            {"title": "No text", "url": url, "content": ""},
        )
    ).search("q")
    assert found == [WebResult(url, url, "x" * MAX_TEXT_CHARS)]


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(432, json={"detail": "private text"}),
        lambda _: httpx.Response(200, text="not json"),
        lambda _: httpx.Response(200, json={"detail": "no results key"}),
        lambda _: httpx.Response(200, json=["a list"]),
        lambda _: httpx.Response(200, json={"results": ["text"]}),
        _timeout,
    ],
    ids=["plan limit", "not json", "wrong shape", "list", "wrong item", "timeout"],
)
async def test_every_failure_is_a_web_search_error(
    handler: Handler, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="nexusmind"), pytest.raises(WebSearchError):
        await _search(handler).search("my question")
    assert "my question" not in caplog.text
    assert "private text" not in caplog.text


def test_a_web_citation_has_the_shape_the_client_reads() -> None:
    [citation] = web_citations_of([WebResult("DNS", "https://a.example", "x" * 500)])
    assert citation.to_json() == {
        "sourceTitle": "DNS",
        "sourceType": "WEB",
        "url": "https://a.example",
        "excerpt": "x" * 280,
    }
