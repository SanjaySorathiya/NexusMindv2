"""Ingestion pipeline: extract, chunk, embed, index, READY. SQLite and fakes, no network."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete

from ingestion_helpers import WORKSPACE, Rig, Sessions
from nexusmind.db.models import Source, SourceStatus, SourceType
from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.llm.embeddings import EmbeddingError


async def test_text_source_becomes_ready_with_chunks_and_vectors(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(meta={"keep": 1})
    assert await rig.pipeline.start(source_id)
    assert (await rig.get(source_id)).status == SourceStatus.PROCESSING  # type: ignore[union-attr]
    assert await rig.pipeline.run(source_id)

    source = await rig.get(source_id)
    assert source is not None and source.meta is not None
    assert source.status == SourceStatus.READY
    assert source.meta["keep"] == 1
    assert source.meta["chunkCount"] == 1
    assert source.meta["embeddingTokens"] == 2
    assert source.meta["indexedAt"].endswith("Z")
    assert [c.content for c in await rig.chunks(source_id)] == ["hello world"]
    assert set(rig.index.namespaces[WORKSPACE]) == {f"{source_id}#0"}


async def test_pdf_chunks_keep_their_page(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(type=SourceType.PDF, meta={"pages": ["one", "two"]})
    await rig.pipeline.start(source_id)
    await rig.pipeline.run(source_id)
    assert [c.meta for c in await rig.chunks(source_id)] == [{"page": 1}, {"page": 2}]


async def test_run_twice_does_not_duplicate(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    for _ in range(2):  # a crash before the commit: PROCESSING again
        await rig.set(source_id, status=SourceStatus.PROCESSING)
        assert await rig.pipeline.start(source_id)
        assert await rig.pipeline.run(source_id)
    assert len(await rig.chunks(source_id)) == 1
    assert len(rig.index.namespaces[WORKSPACE]) == 1


@pytest.mark.parametrize("status", [SourceStatus.READY, SourceStatus.FAILED])
async def test_finished_source_is_not_started(
    session_factory: Sessions, status: SourceStatus
) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(status=status)
    assert not await rig.pipeline.start(source_id)
    assert (await rig.get(source_id)).status == status  # type: ignore[union-attr]


async def test_missing_source_is_not_started(session_factory: Sessions) -> None:
    assert not await Rig(session_factory).pipeline.start("nope")


async def test_start_refreshes_updated_at(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    await rig.age(source_id, datetime.now(UTC) - timedelta(hours=1), SourceStatus.PROCESSING)
    await rig.pipeline.start(source_id)
    source = await rig.get(source_id)
    assert source is not None
    age = datetime.now(UTC).replace(tzinfo=None) - source.updated_at.replace(tzinfo=None)
    assert age < timedelta(minutes=1)


async def test_website_saves_text_title_and_metadata(session_factory: Sessions) -> None:
    async def extract(*_: Any) -> ExtractedContent:
        return ExtractedContent(text="page text", title="N" * 300, metadata={"sourceUrl": "u"})

    rig = Rig(session_factory, extract=extract)
    source_id = await rig.add_source(type=SourceType.WEBSITE, content=None, url="https://ex.com")
    await rig.pipeline.start(source_id)
    await rig.pipeline.run(source_id)
    source = await rig.get(source_id)
    assert source is not None and source.meta is not None
    assert source.content == "page text"
    assert source.title == "N" * 200
    assert source.meta["sourceUrl"] == "u"


async def test_empty_content_is_an_extraction_error(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(content="  ")
    await rig.pipeline.start(source_id)
    with pytest.raises(ExtractionError):
        await rig.pipeline.run(source_id)


async def test_embedding_error_leaves_no_chunks(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    rig.embeddings.failures = 1
    source_id = await rig.add_source()
    await rig.pipeline.start(source_id)
    with pytest.raises(EmbeddingError):
        await rig.pipeline.run(source_id)
    assert await rig.chunks(source_id) == []
    assert rig.index.namespaces == {}


@pytest.mark.parametrize("gone", ["deleted", "failed by the reaper"])
async def test_vectors_are_removed_when_source_goes_away_during_run(
    session_factory: Sessions, gone: str
) -> None:
    async def extract(source: Source, _: Any) -> ExtractedContent:
        async with session_factory() as db:
            if gone == "deleted":
                await db.execute(delete(Source).where(Source.id == source.id))
            await db.commit()
        if gone != "deleted":
            await rig.set(source.id, status=SourceStatus.FAILED)
        return ExtractedContent(text="hello")

    rig = Rig(session_factory, extract=extract)
    source_id = await rig.add_source()
    await rig.pipeline.start(source_id)
    assert not await rig.pipeline.run(source_id)
    assert rig.index.source_ids(WORKSPACE) == set()
    assert await rig.chunks(source_id) == []


async def test_fail_saves_the_message_and_keeps_metadata(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(meta={"keep": 1}, status=SourceStatus.PROCESSING)
    assert await rig.pipeline.fail(source_id, "No captions")
    source = await rig.get(source_id)
    assert source is not None
    assert source.status == SourceStatus.FAILED
    assert source.meta == {"keep": 1, "processingError": "No captions"}


async def test_fail_never_touches_a_ready_source(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source(status=SourceStatus.READY)
    assert not await rig.pipeline.fail(source_id, "late error")
    assert (await rig.get(source_id)).status == SourceStatus.READY  # type: ignore[union-attr]


async def test_overlapping_run_keeps_the_vectors_of_a_ready_source(
    session_factory: Sessions,
) -> None:
    """Kafka can hand one job to two consumers. The slower one must not undo the result."""

    async def extract(source: Source, _: Any) -> ExtractedContent:
        await rig.set(source.id, status=SourceStatus.READY)  # the other run finished first
        return ExtractedContent(text="hello")

    rig = Rig(session_factory, extract=extract)
    source_id = await rig.add_source()
    await rig.pipeline.start(source_id)
    assert not await rig.pipeline.run(source_id)
    assert rig.index.source_ids(WORKSPACE) == {source_id}
