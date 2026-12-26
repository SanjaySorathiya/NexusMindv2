"""Checkpoints and resume of the ingestion graph. In-memory saver, SQLite and fakes."""

from typing import Any

import pytest

from ingestion_helpers import SETTINGS, WORKSPACE, Rig, Sessions
from nexusmind.db.models import SourceStatus, SourceType
from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.ingestion.extractors.errors import TemporaryExtractionError
from nexusmind.llm.embeddings import EmbeddingError
from nexusmind.sources.service import reset_for_retry
from nexusmind.vectorstore import VectorStoreError


class CountingExtract:
    """Stands in for Firecrawl: counts calls (credits)."""

    def __init__(self, text: str = "page text") -> None:
        self.calls = 0
        self.text = text
        self.error: Exception | None = None

    async def __call__(self, *_: Any) -> ExtractedContent:
        self.calls += 1
        if self.error:
            raise self.error
        return ExtractedContent(text=self.text, metadata={"sourceUrl": "u"})


async def add_website(rig: Rig) -> str:
    return await rig.add_source(type=SourceType.WEBSITE, content=None, url="https://ex.com")


async def attempt(rig: Rig, source_id: str) -> bool:
    assert await rig.pipeline.start(source_id)
    return await rig.pipeline.run(source_id)


def test_graph_has_the_planned_nodes(session_factory: Sessions) -> None:
    nodes = set(Rig(session_factory).pipeline.graph.get_graph().nodes)
    assert {"store", "extract", "chunk", "embed", "index", "finalize"} <= nodes


async def test_next_try_does_not_extract_again(session_factory: Sessions) -> None:
    extract = CountingExtract()
    rig = Rig(session_factory, extract=extract)
    rig.embeddings.failures = 1
    source_id = await add_website(rig)
    with pytest.raises(EmbeddingError):
        await attempt(rig, source_id)
    assert await attempt(rig, source_id)
    assert extract.calls == 1
    source = await rig.get(source_id)
    assert source is not None and source.meta is not None
    assert (source.content, source.meta["sourceUrl"]) == ("page text", "u")


async def test_index_failure_does_not_embed_again(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    rig.index.error = ConnectionError("pinecone down")
    with pytest.raises(VectorStoreError):
        await attempt(rig, source_id)
    rig.index.error = None
    assert await attempt(rig, source_id)
    assert rig.embeddings.calls == 1
    assert rig.index.source_ids(WORKSPACE) == {source_id}


async def test_failed_extract_runs_again(session_factory: Sessions) -> None:
    extract = CountingExtract()
    extract.error = TemporaryExtractionError("later")
    rig = Rig(session_factory, extract=extract)
    source_id = await add_website(rig)
    with pytest.raises(TemporaryExtractionError):
        await attempt(rig, source_id)
    extract.error = None
    assert await attempt(rig, source_id)
    assert extract.calls == 2


async def test_user_retry_continues_after_a_worker_restart(session_factory: Sessions) -> None:
    extract = CountingExtract()
    first = Rig(session_factory, extract=extract)
    first.embeddings.failures = 1
    source_id = await add_website(first)
    with pytest.raises(EmbeddingError):
        await attempt(first, source_id)
    await first.pipeline.fail(source_id, "Could not create embeddings. Please retry.")

    async with session_factory() as db:
        source = await first.get(source_id)
        assert source is not None
        await reset_for_retry(db, await db.merge(source))
    second = Rig(session_factory, extract=extract, checkpoints=first.checkpoints)
    assert await attempt(second, source_id)
    assert extract.calls == 1
    saved = await second.get(source_id)
    assert saved is not None and saved.meta is not None
    assert "processingError" not in saved.meta


async def test_new_embedding_settings_drop_the_old_checkpoint(session_factory: Sessions) -> None:
    extract = CountingExtract()
    first = Rig(session_factory, extract=extract)
    first.index.error = ConnectionError("pinecone down")
    source_id = await add_website(first)
    with pytest.raises(VectorStoreError):
        await attempt(first, source_id)

    settings = SETTINGS.model_copy(update={"embedding_model": "text-embedding-3-large"})
    second = Rig(session_factory, extract=extract, checkpoints=first.checkpoints, settings=settings)
    assert await attempt(second, source_id)
    assert extract.calls == 2
    assert second.embeddings.calls == 1


async def test_checkpoints_are_deleted_when_ready(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    assert await attempt(rig, source_id)
    assert await rig.checkpoints.thread_ids() == set()


async def test_checkpoints_are_kept_after_a_failure(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    rig.embeddings.failures = 1
    source_id = await rig.add_source()
    with pytest.raises(EmbeddingError):
        await attempt(rig, source_id)
    assert await rig.checkpoints.thread_ids() == {f"ingest:{source_id}"}


async def test_unchanged_source_is_not_embedded_again(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    assert await attempt(rig, source_id)
    source = await rig.get(source_id)
    assert source is not None and source.meta is not None
    assert len(source.meta["contentHash"]) == 64

    await rig.set(source_id, status=SourceStatus.PENDING)
    assert await attempt(rig, source_id)
    assert rig.embeddings.calls == 1
    assert len(await rig.chunks(source_id)) == 1
    again = await rig.get(source_id)
    assert again is not None and again.status == SourceStatus.READY


async def test_changed_text_is_indexed_again(session_factory: Sessions) -> None:
    rig = Rig(session_factory)
    source_id = await rig.add_source()
    assert await attempt(rig, source_id)
    await rig.set(source_id, status=SourceStatus.PENDING, content="new text")
    assert await attempt(rig, source_id)
    assert rig.embeddings.calls == 2
    assert [c.content for c in await rig.chunks(source_id)] == ["new text"]
