"""Source data access. Workspace ownership is checked by `OwnedWorkspace` before these run."""

import logging
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.core.errors import BadRequestError, NotFoundError
from nexusmind.db.models import Source, SourceChunk, SourceStatus, SourceType
from nexusmind.events import SOURCE_CREATED, EventProducer, publish_json
from nexusmind.ingestion.content_hash import HASH_KEY
from nexusmind.sources.schemas import ListQuery
from nexusmind.vectorstore import VectorStore, VectorStoreError

logger = logging.getLogger("nexusmind.sources")

QUEUE_FAILED_MESSAGE = "Could not start processing. Please retry."


async def list_sources(db: AsyncSession, workspace_id: str, query: ListQuery) -> list[Source]:
    """Newest first. `q` matches title or content, case-insensitive (Prisma `contains`)."""
    stmt = select(Source).where(Source.workspace_id == workspace_id)
    if query.type:
        stmt = stmt.where(Source.type == SourceType(query.type))
    if query.status:
        stmt = stmt.where(Source.status == SourceStatus(query.status))
    if query.q:
        stmt = stmt.where(
            or_(
                Source.title.icontains(query.q, autoescape=True),
                Source.content.icontains(query.q, autoescape=True),
            )
        )
    rows = await db.execute(stmt.order_by(Source.created_at.desc(), Source.id.desc()))
    return list(rows.scalars())


async def get_source(db: AsyncSession, workspace_id: str, source_id: str) -> Source:
    source = (
        await db.execute(
            select(Source).where(Source.id == source_id, Source.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if source is None:
        raise NotFoundError("Source not found")
    return source


async def create_source(
    db: AsyncSession,
    *,
    workspace_id: str,
    type: SourceType,
    title: str,
    content: str | None = None,
    url: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> Source:
    source = Source(
        workspace_id=workspace_id,
        type=type,
        title=title,
        content=content,
        url=url,
        status=SourceStatus.PENDING,
        meta=metadata,
    )
    db.add(source)
    await db.commit()
    await db.refresh(source)
    return source


async def queue_processing(
    db: AsyncSession, producer: EventProducer | None, source: Source
) -> Source:
    """Publish `source.created` after the row is saved.

    If Kafka refuses the event, the source is marked FAILED at once (the user can retry),
    instead of waiting for the stale-job reaper.
    """
    try:
        await publish_json(
            producer,
            SOURCE_CREATED,
            key=source.id,
            payload={"sourceId": source.id, "workspaceId": source.workspace_id},
        )
    except Exception:
        logger.exception("Could not publish %s for source %s", SOURCE_CREATED, source.id)
        source.status = SourceStatus.FAILED
        source.meta = {**(source.meta or {}), "processingError": QUEUE_FAILED_MESSAGE}
        await db.commit()
        await db.refresh(source)
    return source


async def delete_source(db: AsyncSession, workspace_id: str, source_id: str) -> Source:
    """Delete one source. Chunk rows go by ON DELETE CASCADE. Returns the deleted row."""
    source = await get_source(db, workspace_id, source_id)
    await db.execute(delete(Source).where(Source.id == source.id))
    await db.commit()
    return source


async def bulk_delete(db: AsyncSession, workspace_id: str, source_ids: list[str]) -> list[Source]:
    """All or nothing: if any id is not in the workspace, nothing is deleted (404).

    The old server deleted one by one and stopped at the first missing id, leaving a
    partial delete. This version checks every id first.
    """
    wanted = set(source_ids)
    rows = list(
        (
            await db.execute(
                select(Source).where(Source.workspace_id == workspace_id, Source.id.in_(wanted))
            )
        ).scalars()
    )
    if len(rows) != len(wanted):
        raise NotFoundError("Source not found")
    await db.execute(delete(Source).where(Source.id.in_(wanted)))
    await db.commit()
    return rows


async def delete_vectors(
    vectors: VectorStore | None, workspace_id: str, source_ids: list[str]
) -> None:
    """Delete the Pinecone chunks of deleted sources. Best effort: errors are logged."""
    if vectors is None:
        logger.warning("Pinecone not configured, vectors of %s not deleted", source_ids)
        return
    try:
        await vectors.delete_sources(workspace_id, source_ids)
    except VectorStoreError:
        logger.error("Failed to delete vectors of sources %s", source_ids)


async def reset_for_retry(db: AsyncSession, source: Source) -> Source:
    """Refuse READY or PROCESSING. Otherwise drop old chunks, clear the error, set PENDING."""
    if source.status == SourceStatus.PROCESSING:
        raise BadRequestError("Source is already being processed")
    if source.status == SourceStatus.READY:
        raise BadRequestError("Source is already processed and ready")

    await db.execute(delete(SourceChunk).where(SourceChunk.source_id == source.id))
    # The chunk rows are gone, so the old hash must not let the worker skip this source.
    dropped = {"processingError", HASH_KEY}
    meta = {k: v for k, v in (source.meta or {}).items() if k not in dropped}
    source.meta = meta
    source.status = SourceStatus.PENDING
    await db.commit()
    await db.refresh(source)
    return source
