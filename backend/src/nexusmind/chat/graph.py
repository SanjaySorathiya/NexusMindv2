"""The chat graph: load, then a cached answer, or rewrite, search, overview and generate.

With web search on, `decide_web` runs before `generate`. If the web is needed, `ask_web` pauses
the graph until the user says yes or no, and after a yes `search_web` runs.

The graph starts while the message is still being checked, so the user waits less. Until the
message is accepted it only reads: `reuse` and `generate` wait for `TurnContext.accepted`.
Saving the answer comes after the graph (see `turn.py`), so an answer that was stopped or
blocked is saved too.

The graph sends events to the stream writer: `{"citations": [...]}`, `{"text": "..."}` and
`{"blocked": True}`.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from litellm.router import Router
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.cache import Cache, llm_cache_key
from nexusmind.chat.approval import MAX_TOKENS as DECIDE_TOKENS
from nexusmind.chat.approval import search_text
from nexusmind.chat.rewrite import MAX_TOKENS as REWRITE_TOKENS
from nexusmind.chat.rewrite import search_question
from nexusmind.db.models import Source, SourceStatus
from nexusmind.llm import create_chat_model
from nexusmind.llm.tokens import count_tokens
from nexusmind.memory import Memory, MemoryStore
from nexusmind.rag.prompt import (
    RULE_TEXTS,
    WEB_FAILED,
    WEB_UNAVAILABLE,
    build_system_prompt,
)
from nexusmind.rag.retrieve import (
    RetrievedChunk,
    Retriever,
    SourceItem,
    citations_of,
    source_overview,
)
from nexusmind.rag.web_search import WebResult, WebSearch, WebSearchError, web_citations_of
from nexusmind.safety import AnswerBlocked, Guard, GuardError, guard_answer, keep_safe
from nexusmind.safety.answer import leaks

logger = logging.getLogger("nexusmind.chat.graph")

RECURSION_LIMIT = 12  # the longest path has 8 steps
HISTORY_CHARS = 60_000  # about 15,000 tokens, the newest messages win
_RULES_VERSION = hashlib.sha256("".join(RULE_TEXTS).encode()).hexdigest()[:12]


class ChatState(BaseModel):
    """Plain values only: a paused graph is stored in Postgres and must stay readable."""

    user_id: str
    workspace_id: str
    conversation_id: str
    question: str
    model: str
    history: list[tuple[str, str]]  # ends with the question
    first_message: bool
    summary: str | None = None
    found_memories: list[str] | None = None  # not checked yet, None: not searched yet
    memories: list[str] = Field(default_factory=list)
    has_ready_source: bool = False
    cache_key: str | None = None
    cached: dict[str, Any] | None = None
    search_for: str | None = None
    passages: list[RetrievedChunk] = Field(default_factory=list)
    overview: list[SourceItem] = Field(default_factory=list)
    all_kept: bool = True  # False if the safety check left something out
    web_search: bool = False  # the button in the client
    web_query: str | None = None  # what the user is asked to approve
    web_approved: bool | None = None  # None: not asked, or no reply yet
    web_results: list[WebResult] = Field(default_factory=list)


@dataclass
class TurnContext:
    """Shared with the turn. Lives outside the state, so a stopped turn can read it."""

    accepted: asyncio.Event = field(default_factory=asyncio.Event)  # the message check passed
    prompt: str = ""
    written: list[str] = field(default_factory=list)
    reported: int | None = None  # the real number, known at the end of a full answer
    cache_key: str | None = None  # where a complete answer may be stored

    def tokens(self) -> int:
        """The real number, or an estimate when the answer was cut."""
        if self.reported is not None:
            return self.reported
        if not self.prompt:
            return 0
        return count_tokens(self.prompt) + count_tokens("".join(self.written))


ChatGraph = CompiledStateGraph[ChatState, TurnContext, ChatState, ChatState]


def limit_history(messages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The newest messages that fit. The last one is always kept."""
    kept: list[tuple[str, str]] = []
    room = HISTORY_CHARS
    for role, text in reversed(messages):
        room -= len(text)
        if kept and room < 0:
            break
        kept.append((role, text))
    return kept[::-1]


class ChatNodes:
    """One method per node."""

    def __init__(
        self,
        *,
        sessions: async_sessionmaker[AsyncSession],
        router: Router,
        retriever: Retriever,
        guard: Guard,
        cache: Cache | None,
        memory: MemoryStore | None,
        web: WebSearch | None,
        secrets: frozenset[str],
    ) -> None:
        self._sessions = sessions
        self._router = router
        self._retriever = retriever
        self._guard = guard
        self._cache = cache
        self._memory = memory
        self._web = web
        self._secrets = secrets

    async def load(self, state: ChatState) -> dict[str, Any]:
        """The state of the sources and, for the first message of a chat, a cached answer."""
        async with self._sessions() as db:
            rows = (
                await db.execute(
                    select(Source.id, Source.status, Source.updated_at)
                    .where(Source.workspace_id == state.workspace_id)
                    .order_by(Source.id)
                )
            ).all()
        result: dict[str, Any] = {
            "has_ready_source": any(row.status == SourceStatus.READY for row in rows)
        }
        # Web answers get old, so with web search on the cache is not read and not written.
        if not state.first_message or self._cache is None or state.web_search:
            return result
        found = await self._find_memories(state)
        sources = [[row.id, row.status.value, row.updated_at.isoformat()] for row in rows]
        # Only the user's own notes: Mem0 learns from every answer, so with the learned
        # memories a repeat question would never have the same key.
        notes = [m.memory for m in found if m.source == "manual"]
        key = self._cache_key(self._cache, state, sorted(notes), sources)
        return {
            **result,
            "found_memories": [m.memory for m in found],
            "cache_key": key,
            "cached": await self._cache.get(key),
        }

    async def _find_memories(self, state: ChatState) -> list[Memory]:
        if self._memory is None:
            return []
        return await self._memory.for_chat(state.user_id, state.workspace_id, state.question)

    async def memories(self, state: ChatState) -> dict[str, Any]:
        """Runs next to the search. Leaves out memories that try to command the assistant."""
        found = state.found_memories
        if found is None:
            found = [m.memory for m in await self._find_memories(state)]
        return {"memories": await keep_safe(found, str, self._guard, self._cache)}

    @staticmethod
    def _cache_key(cache: Cache, state: ChatState, notes: list[str], sources: Any) -> str:
        """Changes with everything the answer depends on."""
        facts = json.dumps([_RULES_VERSION, sources, notes])
        return llm_cache_key(
            cache,
            workspace_id=state.workspace_id,
            question=state.question,
            source_version=hashlib.sha256(facts.encode()).hexdigest()[:32],
            model=state.model,
        )

    async def reuse(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict[str, Any]:
        """Send the cached answer. It passed the checks when it was written."""
        assert state.cached is not None  # noqa: S101
        await runtime.context.accepted.wait()
        logger.info("Answer from the cache")
        runtime.context.reported = 0
        runtime.stream_writer({"citations": state.cached["citations"]})
        runtime.stream_writer({"text": state.cached["answer"]})
        return {}

    async def rewrite(self, state: ChatState) -> dict[str, Any]:
        if state.first_message:
            return {"search_for": state.question}
        model = create_chat_model(self._router, temperature=0, max_tokens=REWRITE_TOKENS)
        found = await search_question(model, state.history[:-1], state.question)
        return {"search_for": found}

    async def search(self, state: ChatState) -> dict[str, Any]:
        """Search and rerank, then leave out unsafe passages. Citation numbers come after this."""
        assert state.search_for is not None  # noqa: S101
        found = await self._retriever.retrieve(state.workspace_id, state.search_for)
        safe = await keep_safe(
            found, lambda c: f"{c.source_title}\n{c.text}", self._guard, self._cache
        )
        return {"passages": [asdict(c) for c in safe], "all_kept": len(safe) == len(found)}

    async def overview(self, state: ChatState) -> dict[str, Any]:
        """No passage fits: give the model the list of sources instead."""
        safe, all_kept = await self._safe_overview(state)
        return {
            "overview": [asdict(s) for s in safe],
            "all_kept": state.all_kept and all_kept,
        }

    async def _safe_overview(self, state: ChatState) -> tuple[list[SourceItem], bool]:
        async with self._sessions() as db:
            found = await source_overview(db, state.workspace_id)
        safe = await keep_safe(found, lambda s: f"{s.title}\n{s.preview}", self._guard, self._cache)
        return safe, len(safe) == len(found)

    async def decide_web(self, state: ChatState) -> dict[str, Any]:
        """Find the text for a web search, or nothing when the web is not needed."""
        only_chatting = state.has_ready_source and state.search_for is None  # such as "thanks!"
        if self._web is None or only_chatting:
            return {}
        texts = [f"{c.source_title}: {c.text}" for c in state.passages] or [
            f"{s.title}: {s.preview}" for s in state.overview
        ]
        model = create_chat_model(self._router, temperature=0, max_tokens=DECIDE_TOKENS)
        query = await search_text(model, state.history[:-1], state.question, texts)
        if query is None or not await self._may_be_shown(query):
            return {}
        return {"web_query": query}

    async def _may_be_shown(self, query: str) -> bool:
        """The search text is shown to the user and leaves the app, so check it like an answer."""
        try:
            unsafe = leaks(query, self._secrets) or await self._guard.answer_is_unsafe(query)
        except GuardError:
            unsafe = True
        if unsafe:
            logger.warning("Web search text left out by the safety check")
        return not unsafe

    async def ask_web(self, state: ChatState) -> dict[str, Any]:
        """Wait for the user. A resumed node runs again from its start: add nothing here."""
        return {"web_approved": interrupt({"query": state.web_query})}

    async def search_web(self, state: ChatState) -> dict[str, Any]:
        """Runs only after a yes. An empty list means that the search gave nothing usable."""
        assert self._web is not None and state.web_query is not None  # noqa: S101
        try:
            found = await self._web.search(state.web_query)
        except WebSearchError:
            return {}
        safe = await keep_safe(
            found, lambda r: f"{r.title}\n{r.url}\n{r.text}", self._guard, self._cache
        )
        return {"web_results": [asdict(r) for r in safe]}

    async def _still_there(self, state: ChatState) -> tuple[list[RetrievedChunk], list[SourceItem]]:
        """The graph was paused: leave out sources that were deleted in the meantime."""
        ids = {c.source_id for c in state.passages}
        async with self._sessions() as db:
            rows = await db.execute(
                select(Source.id).where(
                    Source.id.in_(ids),
                    Source.workspace_id == state.workspace_id,
                    Source.status == SourceStatus.READY,
                )
            )
            alive = set(rows.scalars())
        passages = [c for c in state.passages if c.source_id in alive]
        return passages, [] if passages else (await self._safe_overview(state))[0]

    def _web_note(self, state: ChatState) -> str | None:
        if state.web_approved and not state.web_results:
            return WEB_FAILED
        return WEB_UNAVAILABLE if state.web_search and self._web is None else None

    async def generate(self, state: ChatState, runtime: Runtime[TurnContext]) -> dict[str, Any]:
        meter, send = runtime.context, runtime.stream_writer
        passages, overview = state.passages, state.overview
        if state.web_approved is not None:
            passages, overview = await self._still_there(state)
        found = [*citations_of(passages), *web_citations_of(state.web_results)]
        citations = [c.to_json() for c in found]
        await meter.accepted.wait()
        send({"citations": citations})
        system = build_system_prompt(
            chunks=passages,
            overview=overview,
            memories=state.memories,
            summary=state.summary,
            web_results=state.web_results,
            web_note=self._web_note(state),
            can_remember=self._memory is not None,
        )
        meter.prompt = "\n".join([system, *(text for _, text in state.history)])
        model = create_chat_model(self._router, model=state.model, stream_usage=True)

        async def tokens() -> AsyncIterator[str]:
            used = 0
            async for chunk in model.astream([("system", system), *state.history]):
                if chunk.usage_metadata:
                    used += chunk.usage_metadata["total_tokens"]
                if isinstance(chunk.content, str) and chunk.content:
                    meter.written.append(chunk.content)
                    yield chunk.content
            meter.reported = used or None

        try:
            async for block in guard_answer(tokens(), self._guard, self._secrets):
                send({"text": block})
        except AnswerBlocked:
            logger.warning("Answer blocked by the safety check")
            send({"blocked": True})
            return {}
        if state.all_kept:
            meter.cache_key = state.cache_key
        return {}


def _after_load(state: ChatState) -> list[str]:
    if state.cached:
        return ["reuse"]
    return ["memories", "rewrite" if state.has_ready_source else "overview"]


def _after_rewrite(state: ChatState) -> str:
    return "search" if state.search_for else "overview"


def _after_search(state: ChatState) -> str:
    return _after_overview(state) if state.passages else "overview"


def _after_overview(state: ChatState) -> str:
    return "decide_web" if state.web_search else "generate"


def _after_decide(state: ChatState) -> str:
    return "ask_web" if state.web_query else "generate"


def _after_ask(state: ChatState) -> str:
    return "search_web" if state.web_approved else "generate"


def build_chat_graph(nodes: ChatNodes, saver: BaseCheckpointSaver[Any] | None) -> ChatGraph:
    graph = StateGraph(ChatState, TurnContext)
    graph.add_node("load", nodes.load)
    graph.add_node("reuse", nodes.reuse)
    graph.add_node("memories", nodes.memories)
    graph.add_node("rewrite", nodes.rewrite)
    graph.add_node("search", nodes.search)
    graph.add_node("overview", nodes.overview)
    graph.add_node("decide_web", nodes.decide_web)
    graph.add_node("ask_web", nodes.ask_web)
    graph.add_node("search_web", nodes.search_web)
    graph.add_node("generate", nodes.generate, defer=True)  # waits for both branches
    graph.add_edge(START, "load")
    graph.add_conditional_edges("load", _after_load, ["reuse", "memories", "rewrite", "overview"])
    graph.add_conditional_edges("rewrite", _after_rewrite, ["search", "overview"])
    graph.add_conditional_edges("search", _after_search, ["generate", "overview", "decide_web"])
    graph.add_conditional_edges("overview", _after_overview, ["generate", "decide_web"])
    graph.add_conditional_edges("decide_web", _after_decide, ["ask_web", "generate"])
    graph.add_conditional_edges("ask_web", _after_ask, ["search_web", "generate"])
    graph.add_edge("search_web", "generate")
    graph.add_edge("memories", "generate")
    graph.add_edge("reuse", END)
    graph.add_edge("generate", END)
    return graph.compile(checkpointer=saver)
