"""Shared helpers for pipeline, consumer and reaper tests. SQLite and fakes, no network."""

import json
from datetime import datetime
from typing import Any

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.core.config import TestSettings
from nexusmind.db.models import Source, SourceChunk, SourceStatus, SourceType, User, Workspace
from nexusmind.ingestion.pipeline import Pipeline
from nexusmind.vectorstore import VectorStore
from vector_fakes import FakePinecone

Sessions = async_sessionmaker[AsyncSession]
WORKSPACE = "ws-1"
SETTINGS = TestSettings(embedding_dimension=3)


class FakeEmbeddings(Embeddings):
    def __init__(self) -> None:
        self.calls = 0
        self.failures = 0  # how many calls fail before one works

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        if self.failures:
            self.failures -= 1
            raise ConnectionError("secret detail")
        return [[0.1, 0.2, 0.3] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        return [0.1, 0.2, 0.3]


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None, dict[str, Any]]] = []
        self.fail_topics: set[str] = set()

    async def send_and_wait(
        self, topic: str, value: bytes | None = None, key: bytes | None = None
    ) -> None:
        if topic in self.fail_topics:
            raise ConnectionError("kafka down")
        self.sent.append((topic, key.decode() if key else None, json.loads(value or b"{}")))

    def on(self, topic: str) -> list[dict[str, Any]]:
        return [body for name, _, body in self.sent if name == topic]


class MemoryCheckpoints:
    """The in-memory LangGraph saver with the extras of our Postgres one."""

    def __init__(self) -> None:
        self.saver = InMemorySaver()

    async def thread_ids(self) -> set[str]:
        return {thread for thread, rows in self.saver.storage.items() if rows}

    async def delete(self, thread_id: str) -> None:
        await self.saver.adelete_thread(thread_id)


class Rig:
    """A pipeline with fakes around it."""

    def __init__(self, sessions: Sessions, **overrides: Any) -> None:
        self.sessions = sessions
        self.pinecone = FakePinecone()
        self.index = self.pinecone.fake_index
        self.embeddings = FakeEmbeddings()
        self.checkpoints = overrides.pop("checkpoints", None) or MemoryCheckpoints()
        self.pipeline = Pipeline(
            settings=overrides.pop("settings", SETTINGS),
            checkpoints=self.checkpoints,
            sessions=sessions,
            vectors=VectorStore(self.pinecone, "test"),  # type: ignore[arg-type]
            embeddings=self.embeddings,
            **overrides,
        )

    async def add_source(self, **fields: Any) -> str:
        async with self.sessions() as db:
            if await db.get(Workspace, WORKSPACE) is None:
                db.add(User(id="u-1", name="Ada", email="ada@example.com"))
                await db.flush()
                db.add(Workspace(id=WORKSPACE, user_id="u-1", title="W"))
                await db.flush()
            values = {"type": SourceType.TEXT, "title": "T", "content": "hello world", **fields}
            source = Source(workspace_id=WORKSPACE, **values)
            db.add(source)
            await db.commit()
            return source.id

    async def get(self, source_id: str) -> Source | None:
        async with self.sessions() as db:
            return await db.get(Source, source_id)

    async def chunks(self, source_id: str) -> list[SourceChunk]:
        async with self.sessions() as db:
            stmt = select(SourceChunk).where(SourceChunk.source_id == source_id)
            return list((await db.execute(stmt.order_by(SourceChunk.index))).scalars())

    async def set(self, source_id: str, **values: Any) -> None:
        async with self.sessions() as db:
            await db.execute(update(Source).where(Source.id == source_id).values(**values))
            await db.commit()

    async def age(self, source_id: str, when: datetime, status: SourceStatus) -> None:
        await self.set(source_id, updated_at=when, status=status)
