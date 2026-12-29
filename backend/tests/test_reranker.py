"""Jina reranker client. The HTTP calls go to a fake transport, no network."""

import json
import logging
from collections.abc import Callable

import httpx
import pytest

from nexusmind.rag.reranker import JinaReranker, RerankError

Handler = Callable[[httpx.Request], httpx.Response]


def _reranker(handler: Handler) -> JinaReranker:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return JinaReranker(http, api_key="jina-secret", model="jina-test", timeout=5)


async def test_scores_come_back_best_first_with_the_document_position() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        results = [{"index": 0, "relevance_score": 0.1}, {"index": 2, "relevance_score": 0.9}]
        return httpx.Response(200, json={"results": results, "usage": {"total_tokens": 7}})

    ranked = await _reranker(handler).rerank("question", ["a", "b", "c"], top_n=2)

    assert ranked == [(2, 0.9), (0, 0.1)]
    assert requests[0].headers["authorization"] == "Bearer jina-secret"
    assert json.loads(requests[0].content) == {
        "model": "jina-test",
        "query": "question",
        "documents": ["a", "b", "c"],
        "top_n": 2,
        "return_documents": False,
    }


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(429, json={"detail": "private text"}),
        lambda _: httpx.Response(200, text="not json"),
        lambda _: httpx.Response(200, json={"detail": "no results key"}),
        lambda _: httpx.Response(200, json={"results": [{"index": 9, "relevance_score": 1.0}]}),
        _timeout,
    ],
    ids=["rate limit", "not json", "wrong shape", "unknown document", "timeout"],
)
async def test_every_failure_is_a_rerank_error(
    handler: Handler, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="nexusmind"), pytest.raises(RerankError):
        await _reranker(handler).rerank("my question", ["my document"], top_n=1)
    for private in ("my question", "my document", "private text", "jina-secret"):
        assert private not in caplog.text
