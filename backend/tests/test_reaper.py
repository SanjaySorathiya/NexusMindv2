"""Stale-job reaper on SQLite."""

import asyncio
import contextlib
from datetime import UTC, datetime, timedelta

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from sqlalchemy import delete, select

from ingestion_helpers import WORKSPACE, FakeProducer, MemoryCheckpoints, Rig, Sessions
from nexusmind.db.models import (
    ArtifactStatus,
    ArtifactType,
    AuthSession,
    Conversation,
    LearningArtifact,
    Source,
    SourceStatus,
)
from nexusmind.events import SOURCE_STATUS
from nexusmind.llm.embeddings import EmbeddingError
from nexusmind.worker.reaper import Reaper

NOW = datetime.now(UTC)


def make(sessions: Sessions, producer: FakeProducer | None = None, **options: float) -> Reaper:
    values = {"stale_after": 300.0, "interval": 600.0, **options}
    return Reaper(sessions, producer or FakeProducer(), **values)


@pytest.mark.parametrize("status", [SourceStatus.PENDING, SourceStatus.PROCESSING])
async def test_stuck_source_becomes_failed(session_factory: Sessions, status: SourceStatus) -> None:
    rig, producer = Rig(session_factory), FakeProducer()
    source_id = await rig.add_source(meta={"keep": 1})
    await rig.age(source_id, NOW - timedelta(minutes=6), status)
    await make(session_factory, producer).sweep()
    source = await rig.get(source_id)
    assert source is not None and source.meta is not None
    assert source.status == SourceStatus.FAILED
    assert source.meta["keep"] == 1
    assert "5 minutes" in source.meta["processingError"]
    [event] = producer.on(SOURCE_STATUS)
    assert (event["sourceId"], event["status"]) == (source_id, "FAILED")


async def test_recent_or_finished_sources_are_left_alone(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    recent, ready = await rig.add_source(), await rig.add_source()
    await rig.age(recent, NOW - timedelta(minutes=4), SourceStatus.PROCESSING)
    await rig.age(ready, NOW - timedelta(days=1), SourceStatus.READY)
    await make(session_factory).sweep()
    assert (await rig.get(recent)).status == SourceStatus.PROCESSING  # type: ignore[union-attr]
    assert (await rig.get(ready)).status == SourceStatus.READY  # type: ignore[union-attr]


async def test_stuck_artifact_becomes_failed(session_factory: Sessions) -> None:
    await Rig(session_factory).add_source()  # creates the workspace
    async with session_factory() as db:
        artifact = LearningArtifact(
            workspace_id=WORKSPACE,
            type=ArtifactType.QUIZ,
            title="Quiz",
            updated_at=NOW - timedelta(minutes=6),
        )
        db.add(artifact)
        await db.commit()
    await make(session_factory).sweep()
    async with session_factory() as db:
        saved = await db.get(LearningArtifact, artifact.id)
    assert saved is not None and saved.meta is not None
    assert saved.status == ArtifactStatus.FAILED
    assert "processingError" in saved.meta


async def test_only_expired_sessions_are_deleted(session_factory: Sessions) -> None:
    await Rig(session_factory).add_source()  # creates the user
    async with session_factory() as db:
        for token, hours in (("old", -1), ("live", 1)):
            db.add(AuthSession(token=token, user_id="u-1", expires_at=NOW + timedelta(hours=hours)))
        await db.commit()
    await make(session_factory).sweep()
    async with session_factory() as db:
        assert list((await db.execute(select(AuthSession.token))).scalars()) == ["live"]


async def test_loop_waits_first_and_survives_errors(session_factory: Sessions) -> None:
    """After downtime, queued events get one interval to run before anything is reaped."""
    reaper = make(session_factory, interval=0.05)
    sweeps = 0

    async def sweep() -> None:
        nonlocal sweeps
        sweeps += 1
        raise ConnectionError("database down")

    reaper.sweep = sweep  # type: ignore[method-assign]
    task = asyncio.create_task(reaper.run())
    await asyncio.sleep(0.01)
    assert sweeps == 0
    await asyncio.sleep(0.3)
    assert sweeps >= 2
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_only_useful_checkpoints_are_kept(session_factory: Sessions) -> None:
    checkpoints = MemoryCheckpoints()
    rig = Rig(session_factory, checkpoints=checkpoints)
    ids = {}
    for name, status, hours in (
        ("running", SourceStatus.PROCESSING, 0),
        ("failed today", SourceStatus.FAILED, 23),
        ("failed long ago", SourceStatus.FAILED, 25),
        ("ready", SourceStatus.READY, 0),
        ("deleted", SourceStatus.PROCESSING, 0),
    ):
        ids[name] = await rig.add_source()
        rig.embeddings.failures = 1
        await rig.pipeline.start(ids[name])
        with pytest.raises(EmbeddingError):
            await rig.pipeline.run(ids[name])
        await rig.age(ids[name], NOW - timedelta(hours=hours), status)
    async with session_factory() as db:
        await db.execute(delete(Source).where(Source.id == ids["deleted"]))
        await db.commit()
    async with session_factory() as db:
        for name, hours in (("new", 23), ("old", 25)):
            db.add(
                Conversation(
                    id=name, workspace_id=WORKSPACE, updated_at=NOW - timedelta(hours=hours)
                )
            )
        await db.commit()
    for thread in ("chat:new", "chat:old", "chat:deleted", "other:1"):
        config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
        await checkpoints.saver.aput(config, empty_checkpoint(), {}, {})  # type: ignore[arg-type]

    reaper = Reaper(
        session_factory,
        FakeProducer(),
        stale_after=300,
        interval=600,
        checkpoints=checkpoints,
        checkpoint_ttl=24 * 3600,
    )
    await reaper.sweep()
    kept = {f"ingest:{ids['running']}", f"ingest:{ids['failed today']}", "chat:new", "other:1"}
    assert await checkpoints.thread_ids() == kept
