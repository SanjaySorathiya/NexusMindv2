"""One chat turn: run the graph, send the AI SDK stream events, then save the result.

The turn runs in its own task. When the browser leaves or the user presses Stop, only the graph
is cancelled, so the part that was shown is still saved and charged.

The turn starts before the message is checked. Call `accept` or `refuse` afterwards: until then
nothing is written, shown or saved.

A turn can end with a question: "I can search the web for ... Reply yes or no." The paused graph
then stays in Postgres, and the turn of the reply continues it (see `find_pending`).
"""

import asyncio
import json
import logging
import time
import traceback
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from aiokafka import AIOKafkaProducer
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from nexusmind.cache import Cache
from nexusmind.chat.approval import question_for
from nexusmind.chat.graph import RECURSION_LIMIT, ChatGraph, ChatState, TurnContext
from nexusmind.conversations import service as conversations
from nexusmind.conversations.schemas import Citation
from nexusmind.conversations.summary import queue_summary_if_due
from nexusmind.core.quota import record_usage
from nexusmind.db.models import MessageRole
from nexusmind.ingestion.checkpoints import CHAT_THREAD_PREFIX, Checkpoints
from nexusmind.memory import MemoryStore

logger = logging.getLogger("nexusmind.chat.turn")

FAILED_TEXT = "The assistant couldn't finish its reply. Please retry."
BLOCKED_TEXT = "The rest of this answer was removed by the safety check."
BLOCKED_ALL_TEXT = "This answer was removed by the safety check. Please ask in another way."


def _where(error: BaseException) -> str:
    """Type and place only: the message of an error can repeat the user's text."""
    frames = traceback.extract_tb(error.__traceback__)
    place = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    return f"{type(error).__name__}{place}"


@dataclass(frozen=True)
class TurnTools:
    graph: ChatGraph
    sessions: async_sessionmaker[AsyncSession]
    cache: Cache | None = None
    memory: MemoryStore | None = None
    producer: AIOKafkaProducer | None = None
    checkpoints: Checkpoints | None = None


@dataclass(frozen=True)
class Pending:
    """A question about the web that has its reply now."""

    state: ChatState
    go_on: Command[Any] | None  # None: the reply is saved already, the answer after it failed


def _config(conversation_id: str) -> RunnableConfig:
    return {
        "configurable": {"thread_id": f"{CHAT_THREAD_PREFIX}{conversation_id}"},
        "recursion_limit": RECURSION_LIMIT,
    }


async def find_pending(tools: TurnTools, conversation_id: str, approved: bool) -> Pending | None:
    """The paused graph that this yes or no belongs to, if there is one."""
    if tools.checkpoints is None:
        return None
    paused = await tools.graph.aget_state(_config(conversation_id))
    if not paused.next:
        return None
    state = ChatState.model_validate(paused.values)
    if paused.interrupts:
        return Pending(state, Command(resume=approved))
    return Pending(state, None) if state.web_approved is approved else None


class Turn:
    def __init__(
        self,
        tools: TurnTools,
        state: ChatState,
        *,
        pending: Pending | None = None,
        new_conversation: bool = True,
    ) -> None:
        """With `pending`, `state` is its state: the turn answers the question before the pause."""
        self._tools = tools
        self._state = state
        self._pending = pending
        self._new_conversation = new_conversation
        self._asked = False  # ended with a question about the web
        self._context = TurnContext()
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._text_id = uuid4().hex
        self._shown: list[str] = []
        self._citations: list[dict[str, Any]] = []
        self._blocked = self._complete = self._refused = False
        self._decided = asyncio.Event()
        self._began = time.monotonic()
        self._graph_task: asyncio.Task[None] | None = None

    @property
    def conversation_id(self) -> str:
        return self._state.conversation_id

    def start(self) -> asyncio.Task[None]:
        self._graph_task = asyncio.create_task(self._run_graph())
        return asyncio.create_task(self._finish(self._graph_task))

    def accept(self) -> None:
        self._context.accepted.set()
        self._decided.set()

    def refuse(self) -> None:
        """End the turn without a trace. A question that waits for its reply still waits."""
        self._refused = True
        self._decided.set()
        self.stop()

    def stop(self) -> None:
        """Stop writing. Does nothing once the answer is complete."""
        if self._graph_task is not None:
            self._graph_task.cancel()

    async def events(self) -> AsyncIterator[str]:
        """The answer as server-sent events. Leaving early stops the turn."""
        try:
            while (event := await self._queue.get()) is not None:
                yield f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            self.stop()

    def _send(self, kind: str, **fields: Any) -> None:
        self._queue.put_nowait({"type": kind, **fields})

    def _send_text(self, text: str) -> None:
        if not self._shown:
            self._send("text-start", id=self._text_id)
            logger.info("First text after %.1f s", time.monotonic() - self._began)
        self._shown.append(text)
        self._send("text-delta", id=self._text_id, delta=text)

    @property
    def _thread(self) -> str:
        return f"{CHAT_THREAD_PREFIX}{self._state.conversation_id}"

    async def _graph_input(self) -> ChatState | Command[Any] | None:
        if self._pending is not None:
            # A resumed graph can search the web at once, so it does not start before the check.
            await self._context.accepted.wait()
            return self._pending.go_on
        if not self._new_conversation:
            # A question that got no yes or no. New input would continue its old state.
            await self._delete_checkpoint()
        return self._state

    async def _ask(self, query: str) -> None:
        await self._context.accepted.wait()
        self._asked = True
        self._send("start", messageMetadata={"citations": []})
        self._send("start-step")
        self._send_text(question_for(query))

    async def _run_graph(self) -> None:
        events: AsyncIterator[Any] = self._tools.graph.astream(
            await self._graph_input(),
            _config(self._state.conversation_id),
            context=self._context,
            stream_mode=["custom", "updates"],
            durability="exit",  # one write at the end or at a pause, not one per step
        )
        async for mode, event in events:
            if mode == "updates":
                if "__interrupt__" in event:
                    await self._ask(event["__interrupt__"][0].value["query"])
            elif "citations" in event:
                self._citations = event["citations"]
                self._send("start", messageMetadata={"citations": self._citations})
                self._send("start-step")
            elif "text" in event:
                self._send_text(event["text"])
            elif "blocked" in event:
                self._blocked = True

    async def _finish(self, graph_task: asyncio.Task[None]) -> None:
        await self._decided.wait()
        await asyncio.wait({graph_task})
        stopped = graph_task.cancelled()
        error = None if stopped else graph_task.exception()
        if self._refused:
            if self._pending is None:
                await self._delete_checkpoint()
            return
        try:
            if error is not None:
                logger.error("Chat turn failed: %s", _where(error))
                self._send("error", errorText=FAILED_TEXT)
            else:
                if self._blocked:
                    self._send_text(f"\n\n{BLOCKED_TEXT}" if self._shown else BLOCKED_ALL_TEXT)
                    if len(self._shown) == 1:
                        self._citations = []
                        self._send("message-metadata", messageMetadata={"citations": []})
                # Before `finish`: the client then reloads the list and the quota.
                await self._save()
                self._complete = not stopped and not self._blocked and not self._asked
                if self._shown:
                    self._send("text-end", id=self._text_id)
                self._send("finish-step")
                self._send("finish", finishReason="content-filter" if self._blocked else "stop")
        except Exception as exc:
            # Type only: a database error can repeat the text of the message.
            logger.error("Answer not saved: %s", type(exc).__name__)
            self._send("error", errorText=FAILED_TEXT)
        finally:
            self._queue.put_nowait(None)
        # A failed answer after yes or no can be tried again without a second web search.
        waiting = self._asked if error is None else self._pending is not None
        await self._after(bool(self._shown) and error is None, waiting and not stopped)

    async def _save(self) -> None:
        answer = "".join(self._shown).strip()
        async with self._tools.sessions() as db:
            await record_usage(db, self._state.user_id, self._context.tokens())
            if answer:
                await conversations.save_message(
                    db,
                    self._state.conversation_id,
                    MessageRole.ASSISTANT,
                    answer,
                    [Citation.model_validate(c) for c in self._citations],
                )

    async def _delete_checkpoint(self) -> None:
        if self._tools.checkpoints is None:
            return
        try:
            await self._tools.checkpoints.delete(self._thread)
        except Exception as exc:
            logger.warning("Checkpoint not deleted: %s", type(exc).__name__)

    async def _after(self, saved: bool, waiting: bool) -> None:
        """Work the user does not wait for. Every step is best effort."""
        tools, state = self._tools, self._state
        if not waiting:
            await self._delete_checkpoint()
        if saved:
            async with tools.sessions() as db:
                await queue_summary_if_due(db, tools.producer, state.conversation_id)
        if not self._complete or not self._shown:
            return
        answer = "".join(self._shown).strip()
        if tools.cache is not None and self._context.cache_key is not None:
            await tools.cache.set(
                self._context.cache_key, {"answer": answer, "citations": self._citations}
            )
        from_cache = self._context.reported == 0
        if tools.memory is not None and not from_cache:
            await tools.memory.learn(
                state.user_id,
                workspace_id=state.workspace_id,
                conversation_id=state.conversation_id,
                question=state.question,
                answer=answer,
            )
