"""Find the passages that answer a question, in one workspace.

Embed the question, run the hybrid search, load the text from Postgres, rerank, keep the best.
Postgres is the truth: a passage counts only if its source still exists, is READY and belongs
to the workspace. So a deleted source is never quoted, even if its vectors are still there.
"""

import logging
from dataclasses import dataclass

import httpx
from langchain_core.embeddings import Embeddings
from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.conversations.schemas import Citation
from nexusmind.core.config import Settings
from nexusmind.db.models import Source, SourceChunk, SourceStatus
from nexusmind.llm.embeddings import create_embedding_model, embed_texts
from nexusmind.rag.reranker import JinaReranker, Reranker, RerankError
from nexusmind.vectorstore import VectorStore
from nexusmind.vectorstore.store import Match

logger = logging.getLogger("nexusmind.rag")

MAX_QUESTION_CHARS = 4000  # a pasted text must not exceed the limits of the search models
EXCERPT_CHARS = 280
OVERVIEW_SOURCES = 10
PREVIEW_CHARS = 400


@dataclass(frozen=True)
class RetrievedChunk:
    source_id: str
    source_title: str
    source_type: str
    chunk_id: str
    chunk_index: int
    page: int | None
    text: str
    score: float  # from the reranker, or the search rank when it did not run


@dataclass(frozen=True)
class SourceItem:
    """One source in the overview, used when no passage matches the question."""

    title: str
    type: str
    status: str
    preview: str


class Retriever:
    def __init__(
        self,
        *,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        vectors: VectorStore,
        embeddings: Embeddings,
        reranker: Reranker | None,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._vectors = vectors
        self._embeddings = embeddings
        self._reranker = reranker

    async def retrieve(self, workspace_id: str, question: str) -> list[RetrievedChunk]:
        """The best passages, best first. Empty when nothing fits the question."""
        question = question[:MAX_QUESTION_CHARS]
        embedded = await embed_texts(self._embeddings, [question], self._settings)
        matches = await self._vectors.search(
            workspace_id, question, embedded.vectors[0], top_k=self._settings.rag_top_k
        )
        found = await self._load(workspace_id, matches)
        chunks = await self._rank(question, found)
        logger.info("Retrieved %d of %d passages", len(chunks), len(found))
        return chunks

    async def _load(self, workspace_id: str, matches: list[Match]) -> list[RetrievedChunk]:
        """The matches with their text, in the same order. Unknown ones are left out."""
        if not matches:
            return []
        keys = [(match.source_id, match.chunk_index) for match in matches]
        async with self._sessions() as db:
            rows = await db.execute(
                select(SourceChunk, Source.title, Source.type)
                .join(Source, Source.id == SourceChunk.source_id)
                .where(
                    Source.workspace_id == workspace_id,
                    Source.status == SourceStatus.READY,
                    tuple_(SourceChunk.source_id, SourceChunk.index).in_(keys),
                )
            )
            saved = {(c.source_id, c.index): (c, title, kind) for c, title, kind in rows}
        found = []
        for match in matches:
            row = saved.get((match.source_id, match.chunk_index))
            if row is None:
                continue
            chunk, title, kind = row
            found.append(
                RetrievedChunk(
                    source_id=chunk.source_id,
                    source_title=title,
                    source_type=kind.value,
                    chunk_id=chunk.id,
                    chunk_index=chunk.index,
                    page=(chunk.meta or {}).get("page"),
                    text=chunk.content,
                    score=match.score,
                )
            )
        return found

    async def _rank(self, question: str, found: list[RetrievedChunk]) -> list[RetrievedChunk]:
        top_n = self._settings.rag_top_n
        if not found or self._reranker is None:
            return found[:top_n]
        try:
            ranked = await self._reranker.rerank(question, [c.text for c in found], top_n=top_n)
        except RerankError:
            logger.warning("Reranker not available, using the search order")
            return found[:top_n]
        return [
            RetrievedChunk(**{**vars(found[index]), "score": score})
            for index, score in ranked
            if score >= self._settings.rerank_min_score
        ]


def create_retriever(
    settings: Settings,
    *,
    sessions: async_sessionmaker[AsyncSession],
    vectors: VectorStore,
    http: httpx.AsyncClient,
) -> Retriever:
    key = settings.jina_api_key.get_secret_value()
    if not key:
        logger.warning("JINA_API_KEY is empty, passages are not reranked")
    return Retriever(
        settings=settings,
        sessions=sessions,
        vectors=vectors,
        embeddings=create_embedding_model(settings, purpose="query"),
        reranker=JinaReranker(
            http,
            api_key=key,
            model=settings.rerank_model,
            timeout=settings.rerank_timeout_seconds,
        )
        if key
        else None,
    )


def citations_of(chunks: list[RetrievedChunk]) -> list[Citation]:
    """Citation 1 belongs to block `[1]` of the prompt, and so on."""
    return [
        Citation(
            source_id=chunk.source_id,
            source_title=chunk.source_title,
            source_type=chunk.source_type,
            chunk_id=chunk.chunk_id,
            chunk_index=chunk.chunk_index,
            page=chunk.page,
            excerpt=chunk.text[:EXCERPT_CHARS],
            score=chunk.score,
        )
        for chunk in chunks
    ]


async def source_overview(db: AsyncSession, workspace_id: str) -> list[SourceItem]:
    """The newest sources with a short preview, in every status.

    Questions such as "what is my PDF about?" match no passage. With this list the model can
    still answer, and can say that a source is processing or failed.
    """
    start = func.substr(Source.content, 1, PREVIEW_CHARS * 2)  # the full text can be large
    rows = await db.execute(
        select(Source.title, Source.type, Source.status, start)
        .where(Source.workspace_id == workspace_id)
        .order_by(Source.created_at.desc(), Source.id.desc())
        .limit(OVERVIEW_SOURCES)
    )
    return [
        SourceItem(
            title=title,
            type=kind.value,
            status=status.value,
            preview=(text or "").strip()[:PREVIEW_CHARS],
        )
        for title, kind, status, text in rows
    ]
