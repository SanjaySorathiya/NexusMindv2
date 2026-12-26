"""Run the ingestion graph for one source, and keep its status row right.

The worker calls `start`, then `run`, for every try of a `source.created` event. `run`
continues at the step that failed, also after a worker restart or a user retry.
"""

import logging
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.core.config import Settings
from nexusmind.db.models import Source, SourceStatus, utcnow
from nexusmind.ingestion.checkpoints import Checkpoints, thread_id
from nexusmind.ingestion.content_hash import settings_fingerprint
from nexusmind.ingestion.extract import extract_source
from nexusmind.ingestion.graph import (
    GRAPH_VERSION,
    Extract,
    IngestNodes,
    IngestState,
    build_graph,
    update_source,
)
from nexusmind.vectorstore import VectorStore

logger = logging.getLogger("nexusmind.ingestion")

UNFINISHED = (SourceStatus.PENDING, SourceStatus.PROCESSING)


class Pipeline:
    def __init__(
        self,
        *,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        vectors: VectorStore,
        embeddings: Embeddings,
        checkpoints: Checkpoints,
        extract: Extract = extract_source,
    ) -> None:
        self._sessions = sessions
        self._checkpoints = checkpoints
        self._fingerprint = settings_fingerprint(settings, GRAPH_VERSION)
        nodes = IngestNodes(
            settings=settings,
            sessions=sessions,
            vectors=vectors,
            embeddings=embeddings,
            extract=extract,
        )
        self.graph = build_graph(nodes, checkpoints.saver)

    async def start(self, source_id: str) -> bool:
        """Mark PROCESSING. False when there is nothing to do (deleted, READY or FAILED).

        PROCESSING is accepted: it means an earlier run was cut off. `updated_at` is always
        refreshed, so the stale-job reaper leaves a running job alone. This runs before every
        try, so it is not a graph node (a finished node does not run again).
        """
        return await self._update_if(
            source_id, UNFINISHED, status=SourceStatus.PROCESSING, updated_at=utcnow()
        )

    async def run(self, source_id: str) -> bool:
        """Index the source and mark it READY. Raises on failure and keeps the checkpoint.

        False when the source was deleted, reaped or finished by another run meanwhile.
        """
        thread = thread_id(source_id)
        config: RunnableConfig = {"configurable": {"thread_id": thread}}
        # `sync`: each step is saved before the next one starts, so a crash loses one step only.
        result = await self.graph.ainvoke(
            await self._input(source_id, thread, config), config, durability="sync"
        )
        await self._checkpoints.delete(thread)
        return bool(result["outcome"] == "ready")

    async def _input(
        self, source_id: str, thread: str, config: RunnableConfig
    ) -> IngestState | None:
        """None tells LangGraph to continue the saved run."""
        saved = await self.graph.aget_state(config)
        if saved.next and saved.values.get("fingerprint") == self._fingerprint:
            logger.info("Source %s continues at: %s", source_id, ", ".join(saved.next))
            return None
        if saved.values:
            await self._checkpoints.delete(thread)
        return {"source_id": source_id, "fingerprint": self._fingerprint}

    async def fail(self, source_id: str, message: str) -> bool:
        """Mark FAILED with a message that is safe to show. False if it already finished."""
        async with self._sessions() as db:
            row = (await db.execute(select(Source.meta).where(Source.id == source_id))).first()
        if row is None:
            return False
        meta = {**(row.meta or {}), "processingError": message}
        return await self._update_if(source_id, UNFINISHED, status=SourceStatus.FAILED, meta=meta)

    async def _update_if(
        self, source_id: str, statuses: tuple[SourceStatus, ...], **values: Any
    ) -> bool:
        async with self._sessions() as db:
            changed = await update_source(db, source_id, statuses, values)
            await db.commit()
        return changed
