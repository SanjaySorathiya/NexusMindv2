"""Turn one saved source into indexed chunks: extract, chunk, embed, index, READY.

The worker calls `start`, then `run`, for every `source.created` event. Both are safe to
repeat: Pinecone ids are fixed per chunk, and the chunk rows are replaced in one transaction.
4.6 moves these steps into a LangGraph graph with checkpoints.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.embeddings import Embeddings
from sqlalchemy import CursorResult, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.core.config import Settings
from nexusmind.core.schemas import to_js_iso
from nexusmind.db.models import Source, SourceChunk, SourceStatus, utcnow
from nexusmind.ingestion.chunking import Chunk, chunk_content
from nexusmind.ingestion.extract import ExtractedContent, extract_source
from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.llm.embeddings import embed_texts
from nexusmind.vectorstore import VectorStore

logger = logging.getLogger("nexusmind.ingestion")

MAX_TITLE = 200  # same limit as the API
UNFINISHED = (SourceStatus.PENDING, SourceStatus.PROCESSING)

Extract = Callable[[Source, Settings], Awaitable[ExtractedContent]]


class Pipeline:
    def __init__(
        self,
        *,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        vectors: VectorStore,
        embeddings: Embeddings,
        extract: Extract = extract_source,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._vectors = vectors
        self._embeddings = embeddings
        self._extract = extract

    async def start(self, source_id: str) -> bool:
        """Mark PROCESSING. False when there is nothing to do (deleted, READY or FAILED).

        PROCESSING is accepted: it means an earlier run was cut off. `updated_at` is always
        refreshed, so the stale-job reaper leaves a running job alone.
        """
        return await self._update_if(
            source_id, UNFINISHED, status=SourceStatus.PROCESSING, updated_at=utcnow()
        )

    async def run(self, source_id: str) -> bool:
        """Index the source and mark it READY. Raises on failure.

        False when the source was deleted or reaped meanwhile. Its vectors are then removed.
        """
        async with self._sessions() as db:
            source = await db.get(Source, source_id)
        if source is None:
            return False

        content = await self._extract(source, self._settings)
        chunks = await asyncio.to_thread(chunk_content, content)
        if not chunks:
            raise ExtractionError("This source has no content")
        embedded = await embed_texts(
            self._embeddings, [chunk.content for chunk in chunks], self._settings
        )
        await self._vectors.replace_source(source.workspace_id, source.id, chunks, embedded.vectors)
        if await self._finish(source, content, chunks, embedded.metadata):
            return True

        async with self._sessions() as db:
            status = await db.scalar(select(Source.status).where(Source.id == source_id))
        if status == SourceStatus.READY:
            return False  # an overlapping run of the same event finished first
        logger.info("Source %s went away during processing, removing its vectors", source_id)
        await self._vectors.delete_sources(source.workspace_id, [source_id])
        return False

    async def fail(self, source_id: str, message: str) -> bool:
        """Mark FAILED with a message that is safe to show. False if it already finished."""
        async with self._sessions() as db:
            row = (await db.execute(select(Source.meta).where(Source.id == source_id))).first()
        if row is None:
            return False
        meta = {**(row.meta or {}), "processingError": message}
        return await self._update_if(source_id, UNFINISHED, status=SourceStatus.FAILED, meta=meta)

    async def _finish(
        self,
        source: Source,
        content: ExtractedContent,
        chunks: list[Chunk],
        embedding_metadata: dict[str, Any],
    ) -> bool:
        """Save text, chunk rows and READY in one transaction."""
        values: dict[str, Any] = {
            "status": SourceStatus.READY,
            "content": content.text,
            "meta": {
                **(source.meta or {}),
                **content.metadata,
                **embedding_metadata,
                "chunkCount": len(chunks),
                "indexedAt": to_js_iso(utcnow()),
            },
        }
        if content.title:
            values["title"] = content.title[:MAX_TITLE]

        async with self._sessions() as db:
            if not await _update(db, source.id, (SourceStatus.PROCESSING,), values):
                return False
            await db.execute(delete(SourceChunk).where(SourceChunk.source_id == source.id))
            db.add_all(
                SourceChunk(
                    source_id=source.id,
                    index=chunk.index,
                    content=chunk.content,
                    token_count=chunk.token_count,
                    meta={"page": chunk.page} if chunk.page is not None else None,
                )
                for chunk in chunks
            )
            await db.commit()
        return True

    async def _update_if(
        self, source_id: str, statuses: tuple[SourceStatus, ...], **values: Any
    ) -> bool:
        async with self._sessions() as db:
            changed = await _update(db, source_id, statuses, values)
            await db.commit()
        return changed


async def _update(
    db: AsyncSession, source_id: str, statuses: tuple[SourceStatus, ...], values: dict[str, Any]
) -> bool:
    """Update only while the status is one of `statuses`, so no one's result is overwritten."""
    result = await db.execute(
        update(Source).where(Source.id == source_id, Source.status.in_(statuses)).values(values)
    )
    assert isinstance(result, CursorResult)  # noqa: S101
    return result.rowcount == 1
