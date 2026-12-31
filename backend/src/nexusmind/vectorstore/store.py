"""Save, search and delete the chunks of a source in Pinecone.

The document id is `<source_id>#<chunk_index>`, so saving the same chunk twice overwrites it.
Pinecone applies writes a moment later: a new or deleted chunk is not visible at once.
"""

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pinecone import Index, Pinecone
from pinecone.exceptions import NotFoundException

from nexusmind.core.errors import AppError
from nexusmind.ingestion.chunking import Chunk
from nexusmind.vectorstore.index import DENSE_FIELD, TEXT_FIELD

logger = logging.getLogger("nexusmind.vectorstore")

# Pinecone allows 96 documents and 2 MB per request, sparse vectors included.
# One document with 1536 numbers is about 35 KB.
UPSERT_BATCH_SIZE = 32


class VectorStoreError(AppError):
    """Pinecone failed. The message is safe to show. Trying again can help."""

    status_code = 502
    default_message = "Could not save to the search index. Please retry."


@dataclass(frozen=True)
class Match:
    """A found chunk. The score only orders the results, it is not a similarity."""

    source_id: str
    chunk_index: int
    score: float


def _describe(exc: Exception) -> str:
    """Error type and codes only: the message can repeat parts of the source text."""
    codes = [getattr(exc, "status_code", None), getattr(exc, "reason", None)]
    return " ".join([type(exc).__name__, *(str(code) for code in codes if code)])


def _document(
    workspace_id: str, source_id: str, chunk: Chunk, vector: list[float]
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "_id": f"{source_id}#{chunk.index}",
        DENSE_FIELD: vector,
        TEXT_FIELD: chunk.content,
        "workspace_id": workspace_id,
        "source_id": source_id,
        "chunk_index": chunk.index,
    }
    if chunk.page is not None:  # Pinecone refuses null metadata
        document["page"] = chunk.page
    return document


class VectorStore:
    """The SDK client is blocking, so every call runs in a thread."""

    def __init__(self, pinecone: Pinecone, index_name: str) -> None:
        self._pinecone = pinecone
        self._index_name = index_name
        self._index: Index | None = None
        self._lock = threading.Lock()

    def _open_index(self) -> Index:
        """Opened on first use (one lookup call), then shared."""
        with self._lock:
            if self._index is None:
                self._index = self._pinecone.index(self._index_name)
            return self._index

    async def _run[T](
        self, action: str, call: Callable[[Index], T], *, message: str | None = None
    ) -> T:
        def work() -> T:
            return call(self._open_index())

        try:
            return await asyncio.to_thread(work)
        except VectorStoreError:
            raise
        except Exception as exc:
            logger.warning("Pinecone %s failed: %s", action, _describe(exc))
            raise VectorStoreError(message) from exc

    async def connect(self) -> None:
        """Open the connection early: the first call takes about 3 s. A failure is only logged."""
        with contextlib.suppress(VectorStoreError):
            await self._run("connect", lambda index: index.describe_index_stats())

    async def replace_source(
        self, workspace_id: str, source_id: str, chunks: list[Chunk], vectors: list[list[float]]
    ) -> None:
        """Delete the old chunks of the source, then save the new ones."""
        documents = [
            _document(workspace_id, source_id, chunk, vector)
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        await self.delete_sources(workspace_id, [source_id])

        def upsert(index: Index) -> None:
            result = index.documents.batch_upsert(
                namespace=workspace_id,
                documents=documents,
                batch_size=UPSERT_BATCH_SIZE,
                show_progress=False,
            )
            if result.failed_item_count:  # failed batches are reported, not raised
                reasons = sorted({_describe(e.error) for e in result.errors})
                logger.warning(
                    "Pinecone refused %d of %d chunks: %s",
                    result.failed_item_count,
                    len(documents),
                    ", ".join(reasons),
                )
                raise VectorStoreError()

        if documents:
            await self._run("upsert", upsert)

    async def search(
        self, workspace_id: str, question: str, vector: list[float], *, top_k: int
    ) -> list[Match]:
        """Hybrid search: by meaning (dense) and by words (sparse), merged by Pinecone."""

        def search(index: Index) -> list[Match]:
            try:
                result = index.documents.search(
                    namespace=workspace_id,
                    top_k=top_k,
                    score_by=[
                        {"type": "dense_vector", "fields": [DENSE_FIELD], "values": vector},
                        {"type": "sparse_embed", "fields": [TEXT_FIELD], "query": question},
                    ],
                    fusion={"type": "rrf"},
                )
            except NotFoundException:  # nothing was saved in this workspace yet
                return []
            matches = []
            for found in result.matches:
                source_id, _, chunk_index = found.id.rpartition("#")
                matches.append(Match(source_id, int(chunk_index), float(found.score or 0)))
            return matches

        return await self._run(
            "search", search, message="Could not search your sources. Please retry."
        )

    async def delete_sources(self, workspace_id: str, source_ids: list[str]) -> None:
        """Delete every chunk of these sources. A missing namespace counts as done."""

        def delete(index: Index) -> None:
            try:
                index.documents.delete(
                    namespace=workspace_id, filter={"source_id": {"$in": source_ids}}
                )
            except NotFoundException:
                return

        await self._run("delete", delete)

    async def delete_workspace(self, workspace_id: str) -> None:
        """Delete the namespace itself (plans limit their number). Missing counts as done."""

        def delete(index: Index) -> None:
            try:
                index.delete_namespace(name=workspace_id)
            except NotFoundException:
                return

        await self._run("namespace delete", delete)

    def close(self) -> None:
        if self._index is not None:
            self._index.close()
        self._pinecone.close()
