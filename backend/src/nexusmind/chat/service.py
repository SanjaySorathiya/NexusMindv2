"""Check and save a chat message, then start its turn."""

import asyncio
import logging

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.chat.approval import read_reply
from nexusmind.chat.graph import ChatNodes, ChatState, build_chat_graph, limit_history
from nexusmind.chat.schemas import conversation_title
from nexusmind.chat.turn import Turn, TurnTools, find_pending
from nexusmind.conversations import service as conversations
from nexusmind.conversations.summary import recent_messages
from nexusmind.core.config import Settings
from nexusmind.core.resources import AppResources
from nexusmind.db.models import Conversation, Message, MessageRole, Workspace, new_id
from nexusmind.llm import pick_model
from nexusmind.rag.retrieve import Retriever, create_retriever
from nexusmind.rag.web_search import WebSearch
from nexusmind.safety import Guard, Moderator, check_message
from nexusmind.safety.answer import app_secrets

logger = logging.getLogger("nexusmind.chat")

CLOSE_SECONDS = 15.0


def _partial_answer(rows: list[Message], question: str, covered: int) -> Message | None:
    """The answer that a lost connection cut short. A retry of its question replaces it.

    Not when the summary covers it already: the summary counts messages.
    """
    if len(rows) < 2 or len(rows) <= covered or rows[-1].role != MessageRole.ASSISTANT:
        return None
    return rows[-1] if rows[-2].content == question else None


class Chat:
    def __init__(
        self, *, tools: TurnTools, guard: Guard, moderator: Moderator, resources: AppResources
    ) -> None:
        self._tools = tools
        self._guard = guard
        self._moderator = moderator
        self._resources = resources
        self._running: dict[asyncio.Task[None], Turn] = {}

    async def begin(
        self,
        db: AsyncSession,
        workspace: Workspace,
        text: str,
        *,
        conversation_id: str | None = None,
        model: str | None = None,
        regenerate: bool = False,
        web_search: bool = False,
    ) -> tuple[str, Turn]:
        """Returns the conversation id and the running turn. Raises before anything is saved."""
        conversation, rows = None, list[Message]()
        if conversation_id is not None:
            conversation = await conversations.get_conversation(db, workspace.id, conversation_id)
            rows = await conversations.list_messages(db, conversation.id)
        await db.commit()  # give the connection back while the checks run

        summary = conversation.summary if conversation else None
        covered = conversation.summary_message_count if conversation else 0
        replaced = _partial_answer(rows, text, covered) if regenerate else None
        if replaced is not None:
            rows.pop()
        saved = bool(rows) and rows[-1].role == MessageRole.USER and rows[-1].content == text
        messages = [
            ("user" if row.role == MessageRole.USER else "assistant", row.content) for row in rows
        ]
        if not saved:
            messages.append(("user", text))

        router = self._resources.llm_router
        assert router is not None  # noqa: S101
        approved = read_reply(text)
        pending = None
        if conversation is not None and approved is not None:
            pending = await find_pending(self._tools, conversation.id, approved)
        state = (
            pending.state
            if pending
            else ChatState(
                user_id=workspace.user_id,
                workspace_id=workspace.id,
                conversation_id=conversation.id if conversation else new_id(),
                question=text,
                model=pick_model(router, model or workspace.default_model),
                history=limit_history(recent_messages(messages, covered)),
                first_message=len(messages) == 1,
                summary=summary,
                web_search=web_search,
            )
        )
        turn = Turn(self._tools, state, pending=pending, new_conversation=conversation is None)
        task = turn.start()  # searches while the message is checked
        self._running[task] = turn
        task.add_done_callback(self._ended)
        try:
            await check_message(text, self._moderator, self._guard)
            if conversation is None:
                conversation = await conversations.create_conversation(
                    db,
                    workspace.id,
                    conversation_title(text),
                    conversation_id=turn.conversation_id,
                )
            elif conversation.title is None:
                await db.execute(
                    update(Conversation)
                    .where(Conversation.id == conversation.id)
                    .values(title=conversation_title(text))
                )
            if replaced is not None:
                await db.execute(delete(Message).where(Message.id == replaced.id))
            if not saved:
                await conversations.save_message(db, conversation.id, MessageRole.USER, text)
            await db.commit()  # the answer can take long, so do not hold the connection
        except BaseException:
            turn.refuse()
            raise
        turn.accept()
        return conversation.id, turn

    def _ended(self, task: asyncio.Task[None]) -> None:
        self._running.pop(task, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Work after the answer failed: %s", type(error).__name__)

    async def close(self) -> None:
        """Stop the running answers and wait until their text is saved."""
        for turn in self._running.values():
            turn.stop()
        if self._running:
            await asyncio.wait(set(self._running), timeout=CLOSE_SECONDS)


def create_chat(
    settings: Settings,
    resources: AppResources,
    retriever: Retriever | None = None,
    web: WebSearch | None = None,
) -> Chat:
    """Raises if a client is missing. Tests pass their own `retriever` and `web`."""
    r = resources
    if r.db_session_factory is None or r.llm_router is None:
        raise RuntimeError("The chat needs the database and the LLM")
    if r.guard is None or r.moderator is None:
        raise RuntimeError("The chat needs the safety checks")
    if retriever is None:
        if r.vectors is None or r.http is None:
            raise RuntimeError("The chat needs Pinecone")
        retriever = create_retriever(
            settings, sessions=r.db_session_factory, vectors=r.vectors, http=r.http
        )
    tavily_key = settings.tavily_api_key.get_secret_value()
    if web is None and tavily_key and r.http is not None:
        web = WebSearch(r.http, api_key=tavily_key, timeout=settings.tavily_timeout_seconds)
    if web is None:
        logger.warning("TAVILY_API_KEY is empty, the chat cannot search the web")
    nodes = ChatNodes(
        sessions=r.db_session_factory,
        router=r.llm_router,
        retriever=retriever,
        guard=r.guard,
        cache=r.cache,
        memory=r.memory,
        web=web if r.checkpoints else None,  # the approval needs a graph that can pause
        secrets=app_secrets(settings),
    )
    tools = TurnTools(
        graph=build_chat_graph(nodes, r.checkpoints.saver if r.checkpoints else None),
        sessions=r.db_session_factory,
        cache=r.cache,
        memory=r.memory,
        producer=r.kafka_producer,
        checkpoints=r.checkpoints,
    )
    return Chat(tools=tools, guard=r.guard, moderator=r.moderator, resources=r)
