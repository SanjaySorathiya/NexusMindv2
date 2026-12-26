"""The ingestion graph: store, extract, chunk, embed, index, finalize.

LangGraph saves the state after every node. A failed run continues at the node that failed,
so a Pinecone error does not scrape the website or pay for embeddings again.

The state holds plain dicts and lists only: it is stored in Postgres and must stay readable.
Change `GRAPH_VERSION` when the state changes, so old checkpoints are dropped.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any, Literal, TypedDict

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import CursorResult, delete, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.core.config import Settings
from nexusmind.core.schemas import to_js_iso
from nexusmind.db.models import Source, SourceChunk, SourceStatus, utcnow
from nexusmind.ingestion.chunking import Chunk, chunk_content
from nexusmind.ingestion.content_hash import HASH_KEY, content_hash, is_unchanged
from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.llm.embeddings import embed_texts
from nexusmind.vectorstore import VectorStore

logger = logging.getLogger("nexusmind.ingestion.graph")

GRAPH_VERSION = 1
MAX_TITLE = 200  # same limit as the API

Extract = Callable[[Source, Settings], Awaitable[ExtractedContent]]
# ready: indexed now. gone: deleted or reaped meanwhile. superseded: another run finished first.
Outcome = Literal["ready", "gone", "superseded"]


class IngestState(TypedDict, total=False):
    source_id: str
    fingerprint: str
    workspace_id: str
    content: dict[str, Any]  # ExtractedContent
    content_hash: str
    unchanged: bool
    chunks: list[dict[str, Any]]  # Chunk
    vectors: list[list[float]]
    embedding_metadata: dict[str, Any]
    outcome: Outcome


IngestGraph = CompiledStateGraph[IngestState, None, IngestState, IngestState]


async def update_source(
    db: AsyncSession, source_id: str, statuses: tuple[SourceStatus, ...], values: dict[str, Any]
) -> bool:
    """Update only while the status is one of `statuses`, so no one's result is overwritten."""
    result = await db.execute(
        update(Source).where(Source.id == source_id, Source.status.in_(statuses)).values(values)
    )
    assert isinstance(result, CursorResult)  # noqa: S101
    return result.rowcount == 1


class IngestNodes:
    """One method per node. Each one is safe to repeat."""

    def __init__(
        self,
        *,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        vectors: VectorStore,
        embeddings: Embeddings,
        extract: Extract,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._vectors = vectors
        self._embeddings = embeddings
        self._extract = extract

    async def _load(self, source_id: str) -> Source | None:
        async with self._sessions() as db:
            return await db.get(Source, source_id)

    async def store(self, state: IngestState) -> IngestState:
        """Load the saved source row the run works on."""
        source = await self._load(state["source_id"])
        return {"workspace_id": source.workspace_id} if source else {"outcome": "gone"}

    async def extract(self, state: IngestState) -> IngestState:
        source = await self._load(state["source_id"])
        if source is None:
            return {"outcome": "gone"}
        content = await self._extract(source, self._settings)
        value = content_hash(content, self._settings)
        return {
            "content": asdict(content),
            "content_hash": value,
            "unchanged": is_unchanged(source.meta, value),
        }

    async def chunk(self, state: IngestState) -> IngestState:
        chunks = await asyncio.to_thread(chunk_content, ExtractedContent(**state["content"]))
        if not chunks:
            raise ExtractionError("This source has no content")
        return {"chunks": [asdict(chunk) for chunk in chunks]}

    async def embed(self, state: IngestState) -> IngestState:
        texts = [chunk["content"] for chunk in state["chunks"]]
        result = await embed_texts(self._embeddings, texts, self._settings)
        return {"vectors": result.vectors, "embedding_metadata": result.metadata}

    async def index(self, state: IngestState) -> IngestState:
        chunks = [Chunk(**chunk) for chunk in state["chunks"]]
        await self._vectors.replace_source(
            state["workspace_id"], state["source_id"], chunks, state["vectors"]
        )
        return {}

    async def finalize(self, state: IngestState) -> IngestState:
        """Save the result and READY, or clean up when the source went away meanwhile."""
        source_id = state["source_id"]
        source = await self._load(source_id)
        if source is not None and await self._save(source, state):
            return {"outcome": "ready"}

        source = await self._load(source_id)
        if source is not None and source.status == SourceStatus.READY:
            return {"outcome": "superseded"}
        logger.info("Source %s went away during processing, removing its vectors", source_id)
        await self._vectors.delete_sources(state["workspace_id"], [source_id])
        return {"outcome": "gone"}

    async def _save(self, source: Source, state: IngestState) -> bool:
        """Text, chunk rows and READY in one transaction. False if no longer PROCESSING."""
        content = ExtractedContent(**state["content"])
        meta = {
            **(source.meta or {}),
            **content.metadata,
            **state.get("embedding_metadata", {}),
            HASH_KEY: state["content_hash"],
            "indexedAt": to_js_iso(utcnow()),
        }
        values: dict[str, Any] = {
            "status": SourceStatus.READY,
            "content": content.text,
            "meta": meta,
        }
        if content.title:
            values["title"] = content.title[:MAX_TITLE]
        chunks = [Chunk(**chunk) for chunk in state.get("chunks", [])]
        if not state["unchanged"]:
            meta["chunkCount"] = len(chunks)

        async with self._sessions() as db:
            if not await update_source(db, source.id, (SourceStatus.PROCESSING,), values):
                return False
            if not state["unchanged"]:  # else the saved chunks are still right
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


def _after_store(state: IngestState) -> str:
    return END if state.get("outcome") else "extract"


def _after_extract(state: IngestState) -> str:
    if state.get("outcome"):
        return END
    return "finalize" if state["unchanged"] else "chunk"


def build_graph(nodes: IngestNodes, saver: BaseCheckpointSaver[Any]) -> IngestGraph:
    graph = StateGraph(IngestState)
    graph.add_node("store", nodes.store)
    graph.add_node("extract", nodes.extract)
    graph.add_node("chunk", nodes.chunk)
    graph.add_node("embed", nodes.embed)
    graph.add_node("index", nodes.index)
    graph.add_node("finalize", nodes.finalize)
    graph.add_edge(START, "store")
    graph.add_conditional_edges("store", _after_store, ["extract", END])
    graph.add_conditional_edges("extract", _after_extract, ["chunk", "finalize", END])
    graph.add_edge("chunk", "embed")
    graph.add_edge("embed", "index")
    graph.add_edge("index", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=saver)
