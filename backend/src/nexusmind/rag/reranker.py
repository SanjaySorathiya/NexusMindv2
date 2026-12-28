"""Jina reranker: scores passages against the question.

`jina-reranker-v3.5` scores can be negative. Measured on 2026-12-27: passages that answer the
question score above 0 (often 0.1 to 0.8), unrelated ones score below 0.
"""

import logging
from typing import Protocol

import httpx

logger = logging.getLogger("nexusmind.rag.reranker")

JINA_RERANK_URL = "https://api.jina.ai/v1/rerank"


class RerankError(Exception):
    """Reranking failed. The caller continues with the search order."""


class Reranker(Protocol):
    async def rerank(
        self, question: str, documents: list[str], *, top_n: int
    ) -> list[tuple[int, float]]: ...


class JinaReranker:
    def __init__(
        self, http: httpx.AsyncClient, *, api_key: str, model: str, timeout: float
    ) -> None:
        self._http = http
        self._api_key = api_key
        self._model = model
        self._timeout = timeout

    async def rerank(
        self, question: str, documents: list[str], *, top_n: int
    ) -> list[tuple[int, float]]:
        """The best `top_n` as (position in `documents`, score), best first.

        No retry: the user is waiting, and the search order is a good fallback.
        """
        try:
            response = await self._http.post(
                JINA_RERANK_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "model": self._model,
                    "query": question,
                    "documents": documents,
                    "top_n": top_n,
                    "return_documents": False,
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            body = response.json()
            ranked = [(int(r["index"]), float(r["relevance_score"])) for r in body["results"]]
            if any(not 0 <= index < len(documents) for index, _ in ranked):
                raise ValueError("unknown document")
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            # Type and status only: the body can repeat parts of the text.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else ""
            logger.warning("Rerank request failed: %s %s", type(exc).__name__, status)
            raise RerankError() from exc
        logger.info("Reranked %d passages", len(documents))
        return sorted(ranked, key=lambda item: item[1], reverse=True)
