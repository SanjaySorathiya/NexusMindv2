"""Retrieval for chat: hybrid search, reranking, fallback, citations and the source overview."""

import logging
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from pinecone import Pinecone
from sqlalchemy import delete, update

from ingestion_helpers import FakeEmbeddings, Sessions
from nexusmind.core.config import TestSettings
from nexusmind.db.models import Source, SourceChunk, SourceStatus, SourceType, User, Workspace
from nexusmind.ingestion.chunking import Chunk
from nexusmind.llm.embeddings import EmbeddingError
from nexusmind.rag.reranker import RerankError
from nexusmind.rag.retrieve import Retriever, citations_of, source_overview
from nexusmind.vectorstore import VectorStore
from vector_fakes import FakePinecone

WS = "ws-1"
SETTINGS = TestSettings(embedding_dimension=3, rag_top_k=20, rag_top_n=2, rerank_min_score=0.0)


class FakeReranker:
    """Scores by text. Texts without a score get -1."""

    def __init__(self, scores: dict[str, float] | None = None) -> None:
        self.scores = scores
        self.calls: list[tuple[str, list[str]]] = []

    async def rerank(
        self, question: str, documents: list[str], *, top_n: int
    ) -> list[tuple[int, float]]:
        self.calls.append((question, documents))
        if self.scores is None:
            raise RerankError("down")
        ranked = [(i, self.scores.get(text, -1.0)) for i, text in enumerate(documents)]
        return sorted(ranked, key=lambda item: -item[1])[:top_n]


class World:
    """One workspace whose sources are saved in the database and in the fake index."""

    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions
        self.pinecone = FakePinecone()
        self.store = VectorStore(cast(Pinecone, self.pinecone), "test-index")
        self.embeddings = FakeEmbeddings()
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    async def add(
        self,
        source_id: str,
        *texts: str,
        title: str = "Doc",
        type: SourceType = SourceType.TEXT,
        status: SourceStatus = SourceStatus.READY,
        page: int | None = None,
        workspace_id: str = WS,
    ) -> None:
        self.now += timedelta(minutes=1)
        async with self.sessions() as db:
            if await db.get(Workspace, workspace_id) is None:
                db.add(User(id=f"u-{workspace_id}", name="U", email=f"{workspace_id}@example.com"))
                await db.flush()
                db.add(Workspace(id=workspace_id, user_id=f"u-{workspace_id}", title="WS"))
                await db.flush()
            db.add(
                Source(
                    id=source_id,
                    workspace_id=workspace_id,
                    type=type,
                    title=title,
                    status=status,
                    content=" ".join(texts),
                    created_at=self.now,
                )
            )
            await db.flush()
            for i, text in enumerate(texts):
                meta = {"page": page} if page else None
                db.add(
                    SourceChunk(
                        id=f"{source_id}-c{i}",
                        source_id=source_id,
                        index=i,
                        content=text,
                        meta=meta,
                    )
                )
            await db.commit()
        chunks = [Chunk(index=i, content=t, token_count=1, page=page) for i, t in enumerate(texts)]
        await self.store.replace_source(workspace_id, source_id, chunks, [[0.1] * 3] * len(texts))

    def retriever(self, reranker: FakeReranker | None) -> Retriever:
        return Retriever(
            settings=SETTINGS,
            sessions=self.sessions,
            vectors=self.store,
            embeddings=self.embeddings,
            reranker=reranker,
        )


@pytest.fixture
def world(session_factory: Sessions) -> World:
    return World(session_factory)


# --- ranking ------------------------------------------------------------------


async def test_the_reranker_decides_the_order_and_keeps_the_best(world: World) -> None:
    await world.add("s1", "low", "best", "good")
    reranker = FakeReranker({"low": 0.1, "best": 0.9, "good": 0.5})
    chunks = await world.retriever(reranker).retrieve(WS, "question")
    assert [(c.text, c.score) for c in chunks] == [("best", 0.9), ("good", 0.5)]
    assert reranker.calls == [("question", ["low", "best", "good"])]


async def test_passages_below_the_minimum_score_are_dropped(world: World) -> None:
    await world.add("s1", "relevant", "unrelated")
    reranker = FakeReranker({"relevant": 0.2, "unrelated": -0.1})
    chunks = await world.retriever(reranker).retrieve(WS, "question")
    assert [c.text for c in chunks] == ["relevant"]


@pytest.mark.parametrize("reranker", [None, FakeReranker(None)], ids=["no key", "reranker down"])
async def test_without_a_reranker_the_hybrid_order_is_used(
    world: World, reranker: FakeReranker | None
) -> None:
    await world.add("s1", "first", "second", "third")
    chunks = await world.retriever(reranker).retrieve(WS, "question")
    assert [c.text for c in chunks] == ["first", "second"]
    assert chunks[0].score > chunks[1].score


async def test_a_workspace_without_passages_does_not_call_the_reranker(world: World) -> None:
    reranker = FakeReranker({})
    assert await world.retriever(reranker).retrieve("empty", "question") == []
    assert reranker.calls == []


async def test_a_very_long_question_is_cut_for_the_search(world: World) -> None:
    await world.add("s1", "text")
    reranker = FakeReranker({"text": 1.0})
    await world.retriever(reranker).retrieve(WS, "x" * 50_000)
    assert len(reranker.calls[0][0]) == 4000
    assert len(world.pinecone.fake_index.searches[0]["score_by"][1]["query"]) == 4000


async def test_an_embedding_failure_is_not_hidden(world: World) -> None:
    world.embeddings.failures = 1
    with pytest.raises(EmbeddingError):
        await world.retriever(None).retrieve(WS, "question")


async def test_logs_never_hold_the_question_or_the_text(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await world.add("s1", "private passage")
    with caplog.at_level(logging.DEBUG, logger="nexusmind"):
        await world.retriever(FakeReranker(None)).retrieve(WS, "private question")
    assert "private" not in caplog.text


# --- the database is the truth ------------------------------------------------


async def test_a_deleted_source_is_never_returned(world: World) -> None:
    """Its vectors can still be in Pinecone for a moment."""
    await world.add("gone", "old text")
    await world.add("kept", "new text")
    async with world.sessions() as db:
        await db.execute(delete(Source).where(Source.id == "gone"))
        await db.commit()
    assert [c.source_id for c in await world.retriever(None).retrieve(WS, "q")] == ["kept"]


async def test_a_source_that_is_not_ready_is_not_returned(world: World) -> None:
    await world.add("s1", "text")
    async with world.sessions() as db:
        await db.execute(update(Source).values(status=SourceStatus.PROCESSING))
        await db.commit()
    assert await world.retriever(None).retrieve(WS, "q") == []


async def test_a_chunk_of_another_workspace_is_not_returned(world: World) -> None:
    """Even if a vector is saved in the wrong namespace."""
    await world.add("mine", "mine")
    await world.add("other", "other", workspace_id="ws-2")
    index = world.pinecone.fake_index
    index.namespaces[WS].update(index.namespaces["ws-2"])
    assert [c.text for c in await world.retriever(None).retrieve(WS, "q")] == ["mine"]


# --- citations ----------------------------------------------------------------


async def test_citations_follow_the_block_order_and_have_the_old_shape(world: World) -> None:
    await world.add("pdf", "x" * 300, title="Book", type=SourceType.PDF, page=2)
    await world.add("txt", "note", title="Note")
    reranker = FakeReranker({"note": 0.9, "x" * 300: 0.4})
    chunks = await world.retriever(reranker).retrieve(WS, "q")
    assert [c.to_json() for c in citations_of(chunks)] == [
        {
            "sourceId": "txt",
            "sourceTitle": "Note",
            "sourceType": "TEXT",
            "chunkId": "txt-c0",
            "chunkIndex": 0,
            "excerpt": "note",
            "score": 0.9,
        },
        {
            "sourceId": "pdf",
            "sourceTitle": "Book",
            "sourceType": "PDF",
            "chunkId": "pdf-c0",
            "chunkIndex": 0,
            "page": 2,
            "excerpt": "x" * 280,
            "score": 0.4,
        },
    ]


# --- source overview ----------------------------------------------------------


async def test_overview_lists_the_ten_newest_sources_with_a_short_preview(world: World) -> None:
    for number in range(11):
        await world.add(f"s{number}", "  " + "y" * 500, title=f"T{number}")
    async with world.sessions() as db:
        items = await source_overview(db, WS)
    assert [item.title for item in items] == [f"T{n}" for n in range(10, 0, -1)]
    assert items[0].preview == "y" * 400


async def test_overview_shows_sources_that_are_not_ready(world: World) -> None:
    await world.add("s1", title="Broken", status=SourceStatus.FAILED)
    await world.add("s2", "other", workspace_id="ws-2")
    async with world.sessions() as db:
        [item] = await source_overview(db, WS)
    assert (item.title, item.type, item.status, item.preview) == ("Broken", "TEXT", "FAILED", "")
