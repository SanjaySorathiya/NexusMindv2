"""Timer loop that cleans up: stuck sources and artifacts, expired sessions, old checkpoints.

A lost event or a killed worker would leave a source PENDING or PROCESSING forever.
FAILED gives the user a retry button instead of an endless spinner.
"""

import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import CursorResult, and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.db.models import (
    ArtifactStatus,
    AuthSession,
    Conversation,
    LearningArtifact,
    Source,
    SourceStatus,
    utcnow,
)
from nexusmind.events import EventProducer, publish_status
from nexusmind.ingestion.checkpoints import (
    CHAT_THREAD_PREFIX,
    THREAD_PREFIX,
    Checkpoints,
    thread_id,
)

logger = logging.getLogger("nexusmind.worker.reaper")

BATCH = 50  # metadata can hold whole PDF pages, so do not load every row at once


class Reaper:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        producer: EventProducer | None,
        *,
        stale_after: float,
        interval: float,
        checkpoints: Checkpoints | None = None,
        checkpoint_ttl: float = 24 * 3600,
    ) -> None:
        self._sessions = sessions
        self._producer = producer
        self._stale_after = stale_after
        self._interval = interval
        self._checkpoints = checkpoints
        self._checkpoint_ttl = checkpoint_ttl

    async def run(self) -> None:
        """Run until cancelled. It waits first, so events queued during downtime can run."""
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self.sweep()
            except Exception as exc:
                logger.error("Reaper run failed: %s", type(exc).__name__)

    async def sweep(self) -> None:
        now = utcnow()
        cutoff = now - timedelta(seconds=self._stale_after)
        minutes = max(1, round(self._stale_after / 60))
        message = f"Processing did not finish within {minutes} minutes. Please retry."
        sources = await self._fail_stale(Source, cutoff, message)
        for source_id, workspace_id in sources:
            await publish_status(
                self._producer,
                source_id=source_id,
                workspace_id=workspace_id,
                status=SourceStatus.FAILED.value,
                error=message,
            )
        artifacts = await self._fail_stale(
            LearningArtifact,
            cutoff,
            f"Generation did not finish within {minutes} minutes. Delete it and generate it again.",
        )
        async with self._sessions() as db:
            expired = await db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
            await db.commit()
        assert isinstance(expired, CursorResult)  # noqa: S101
        logger.info(
            "Reaper: %d sources and %d artifacts failed, %d expired sessions deleted",
            len(sources),
            len(artifacts),
            expired.rowcount,
        )
        if self._checkpoints is not None:
            await self._delete_checkpoints(self._checkpoints, now)

    async def _delete_checkpoints(self, checkpoints: Checkpoints, now: datetime) -> None:
        """Keep the progress of running sources, and of FAILED ones until the time limit.

        A chat that waits for a yes or no has the same time limit.
        """
        found = await checkpoints.thread_ids()
        threads = {t for t in found if t.startswith(THREAD_PREFIX)}
        chats = {t for t in found if t.startswith(CHAT_THREAD_PREFIX)}
        if not threads and not chats:
            return
        failed_after = now - timedelta(seconds=self._checkpoint_ttl)
        useful = or_(
            Source.status.in_([SourceStatus.PENDING, SourceStatus.PROCESSING]),
            and_(Source.status == SourceStatus.FAILED, Source.updated_at >= failed_after),
        )
        async with self._sessions() as db:
            ids = [t.removeprefix(THREAD_PREFIX) for t in threads]
            rows = await db.execute(select(Source.id).where(Source.id.in_(ids), useful))
            keep = {thread_id(source_id) for source_id in rows.scalars()}
            chat_ids = [t.removeprefix(CHAT_THREAD_PREFIX) for t in chats]
            active = await db.execute(
                select(Conversation.id).where(
                    Conversation.id.in_(chat_ids), Conversation.updated_at >= failed_after
                )
            )
            keep |= {f"{CHAT_THREAD_PREFIX}{chat_id}" for chat_id in active.scalars()}
        old = (threads | chats) - keep
        for thread in old:
            await checkpoints.delete(thread)
        logger.info("Reaper: %d old checkpoints deleted", len(old))

    async def _fail_stale(
        self, model: type[Source] | type[LearningArtifact], cutoff: datetime, message: str
    ) -> list[tuple[str, str]]:
        """Returns (id, workspace id) of every row that was changed."""
        statuses = SourceStatus if model is Source else ArtifactStatus
        stale = (
            model.status.in_([statuses.PENDING, statuses.PROCESSING]),
            model.updated_at < cutoff,
        )
        changed: list[tuple[str, str]] = []
        while True:
            async with self._sessions() as db:
                stmt = select(model.id, model.workspace_id, model.meta).where(*stale).limit(BATCH)
                rows = (await db.execute(stmt)).all()
                for row in rows:
                    # Checked again here: the job may have finished since the select.
                    result = await db.execute(
                        update(model)
                        .where(model.id == row.id, *stale)
                        .values(
                            status=statuses.FAILED,
                            meta={**(row.meta or {}), "processingError": message},
                        )
                        .execution_options(synchronize_session=False)
                    )
                    assert isinstance(result, CursorResult)  # noqa: S101
                    if result.rowcount:
                        changed.append((row.id, row.workspace_id))
                await db.commit()
            if len(rows) < BATCH:
                return changed
