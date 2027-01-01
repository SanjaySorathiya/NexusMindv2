"""The chat turn: request, stream, saved result, cache, stop, errors. No network.

The graph, the database, the cache and the checkpoints are real (SQLite, fakeredis, memory).
The model, the search and the safety model are fakes.
"""

import asyncio
import itertools
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import fakeredis
import httpx
import pytest
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import delete, event, select, update
from sqlalchemy import text as text_sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from nexusmind.api.app import create_app
from nexusmind.auth.deps import get_current_user
from nexusmind.cache import Cache
from nexusmind.chat import create_chat
from nexusmind.chat import graph as graph_module
from nexusmind.chat.rewrite import search_question
from nexusmind.chat.schemas import conversation_title
from nexusmind.chat.turn import BLOCKED_ALL_TEXT, BLOCKED_TEXT, FAILED_TEXT
from nexusmind.core.config import TestSettings
from nexusmind.core.resources import AppResources
from nexusmind.db.base import Base
from nexusmind.db.models import (
    Conversation,
    Message,
    MessageRole,
    Source,
    SourceStatus,
    SourceType,
    User,
    Workspace,
)
from nexusmind.llm import build_router
from nexusmind.memory import Memory
from nexusmind.rag.prompt import WEB_FAILED, WEB_UNAVAILABLE
from nexusmind.rag.retrieve import RetrievedChunk
from nexusmind.rag.web_search import WebResult, WebSearchError
from nexusmind.safety import GuardError

CONTRACT = Path(__file__).parent / "fixtures" / "contract" / "chat_stream_turn.txt"
ANSWER = " ".join(f"Sentence number {n} is about DNS [1]." for n in range(20))
QUESTION = "What is Route 53?"


class FakeGuard:
    passage_version = "v1"

    def __init__(self) -> None:
        self.down = False
        self.wait_for: asyncio.Event | None = None

    async def message_is_attack(self, text: str) -> bool:
        if self.wait_for:
            await self.wait_for.wait()
        if self.down:
            raise GuardError()
        return "ATTACK" in text

    async def passage_is_attack(self, text: str) -> bool:
        return "ATTACK" in text

    async def answer_is_unsafe(self, text: str) -> bool:
        return "BAD" in text


class FakeWeb:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.results = [
            WebResult("Release notes", "https://a.example", "Version 9 is out."),
            WebResult("Blog", "https://b.example", "It is fast."),
        ]
        self.error: Exception | None = None

    async def search(self, query: str) -> list[WebResult]:
        self.queries.append(query)
        if self.error:
            raise self.error
        return self.results


class FakeModerator:
    async def flagged_categories(self, text: str) -> list[str]:
        return ["violence"] if "HARM" in text else []


class FakeRetriever:
    def __init__(self) -> None:
        self.questions: list[str] = []
        self.texts = ["Route 53 is a DNS service.", "It registers domains."]
        self.error: Exception | None = None
        self.pause: asyncio.Event | None = None

    async def retrieve(self, workspace_id: str, question: str) -> list[RetrievedChunk]:
        self.questions.append(question)
        if self.pause:
            await self.pause.wait()
        if self.error:
            raise self.error
        return [
            RetrievedChunk("s1", "Intro", "PDF", f"c{i}", i, None, text, 0.9)
            for i, text in enumerate(self.texts)
        ]


class FakeMemory:
    def __init__(self) -> None:
        self.found: list[str] = []
        self.source = "manual"
        self.learned: list[dict[str, Any]] = []

    async def for_chat(self, user_id: str, workspace_id: str, question: str) -> list[Memory]:
        return [
            Memory(str(i), t, "", "", {"source": self.source}, []) for i, t in enumerate(self.found)
        ]

    async def learn(self, user_id: str, **turn: Any) -> None:
        self.learned.append(turn)


class FakeCheckpoints:
    def __init__(self) -> None:
        self.saver = InMemorySaver()
        self.deleted: list[str] = []

    async def delete(self, thread_id: str) -> None:
        self.deleted.append(thread_id)
        await self.saver.adelete_thread(thread_id)

    async def close(self) -> None:
        return None


@dataclass
class FakeModel:
    """All models of the turn: `ainvoke` rewrites or decides about the web, `astream` answers."""

    answer: str = ANSWER
    rewritten: str | Exception = "What does Route 53 cost?"
    web_query: str = "Route 53 price"
    decisions: int = 0
    usage: int | None = 321
    fail_at: int | None = None
    pause: asyncio.Event | None = None
    prompts: list[list[Any]] = field(default_factory=list)
    rewrites: list[Any] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)

    async def ainvoke(self, messages: Any) -> Any:
        if "if a web search is needed" in messages[0][1]:
            self.decisions += 1
            return SimpleNamespace(content=self.web_query, usage_metadata=None)
        self.rewrites.append(messages)
        if isinstance(self.rewritten, Exception):
            raise self.rewritten
        return SimpleNamespace(content=self.rewritten, usage_metadata=None)

    async def astream(self, messages: Any) -> AsyncIterator[AIMessageChunk]:
        self.prompts.append(list(messages))
        for i in range(0, len(self.answer), 10):
            if self.fail_at is not None and i >= self.fail_at:
                raise RuntimeError("private model text")
            if self.pause is not None and i >= 400:
                await self.pause.wait()
            yield AIMessageChunk(self.answer[i : i + 10])
            await asyncio.sleep(0)
        if self.usage:
            total = {"input_tokens": 1, "output_tokens": 1, "total_tokens": self.usage}
            yield AIMessageChunk("", usage_metadata=total)  # type: ignore[arg-type]


@dataclass
class World:
    """The app with its fakes, one user and one workspace with a READY source."""

    http: httpx.AsyncClient
    resources: AppResources
    sessions: async_sessionmaker[AsyncSession]
    model: FakeModel
    guard: FakeGuard
    retriever: FakeRetriever
    memory: FakeMemory
    checkpoints: FakeCheckpoints
    workspace: Workspace
    web: FakeWeb

    async def send(self, text: str = QUESTION, **body: Any) -> httpx.Response:
        message = {"id": "m", "role": "user", "parts": [{"type": "text", "text": text}]}
        response = await self.http.post(self.url, json={"messages": [message], **body})
        await self.idle()
        return response

    async def idle(self) -> None:
        chat = self.resources.chat
        assert chat is not None
        if chat._running:
            await asyncio.wait(set(chat._running))

    @property
    def url(self) -> str:
        return f"/api/workspaces/{self.workspace.id}/conversations/messages"

    async def rows(self) -> list[tuple[str, str]]:
        async with self.sessions() as db:
            found = await db.execute(select(Message).order_by(Message.created_at, Message.id))
            return [(m.role.value, m.content) for m in found.scalars()]

    async def usage(self) -> int:
        async with self.sessions() as db:
            return (await db.execute(select(User.token_usage))).scalar_one()

    async def set(self, statement: Any) -> None:
        async with self.sessions() as db:
            await db.execute(statement)
            await db.commit()


@pytest.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A database file: the search and the save run at the same time, on their own connections."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'chat.db'}")
    async with engine.begin() as conn:
        await conn.execute(text_sql("PRAGMA journal_mode=WAL"))
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def message_order() -> Iterator[None]:
    """One second between messages. The Windows clock gives fast messages the same time."""
    ticks = itertools.count()

    def set_time(_mapper: Any, _connection: Any, message: Message) -> None:
        message.created_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=next(ticks))

    event.listen(Message, "before_insert", set_time)
    yield
    event.remove(Message, "before_insert", set_time)


@pytest.fixture
async def world(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    message_order: None,
) -> AsyncIterator[World]:
    async with session_factory() as db:
        user = User(name="Ada", email="ada@example.com", email_verified=True)
        db.add(user)
        await db.flush()
        workspace = Workspace(user_id=user.id, title="WS")
        db.add(workspace)
        await db.flush()
        db.add(
            Source(
                id="s1",  # the passages of FakeRetriever belong to it
                workspace_id=workspace.id,
                type=SourceType.PDF,
                title="Intro",
                content="All about DNS",
                status=SourceStatus.READY,
            )
        )
        await db.commit()

    model = FakeModel()

    def fake_create(router: Any, **kwargs: Any) -> FakeModel:
        model.kwargs.append(kwargs)
        return model

    monkeypatch.setattr(graph_module, "create_chat_model", fake_create)
    settings = TestSettings(
        openai_api_key=SecretStr("sk-openai-fake"), mem0_api_key=SecretStr("my-very-own-secret")
    )
    guard, retriever, memory = FakeGuard(), FakeRetriever(), FakeMemory()
    checkpoints, web = FakeCheckpoints(), FakeWeb()
    redis = fakeredis.FakeAsyncRedis(decode_responses=True)
    resources = AppResources(
        db_session_factory=session_factory,
        cache=Cache(redis, version="t", default_ttl_seconds=60),
        llm_router=build_router(settings),
        guard=guard,  # type: ignore[arg-type]
        moderator=FakeModerator(),  # type: ignore[arg-type]
        memory=memory,  # type: ignore[arg-type]
        checkpoints=checkpoints,  # type: ignore[arg-type]
    )
    resources.chat = create_chat(settings, resources, retriever, web)  # type: ignore[arg-type]
    app = create_app(settings)
    app.state.resources = resources

    async def current_user() -> User:
        async with session_factory() as db:
            return (await db.execute(select(User))).scalar_one()

    app.dependency_overrides[get_current_user] = current_user
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield World(
            http,
            resources,
            session_factory,
            model,
            guard,
            retriever,
            memory,
            checkpoints,
            workspace,
            web,
        )
    await resources.chat.close()


def events(raw: str) -> list[dict[str, Any]]:
    lines = [line.removeprefix("data: ") for line in raw.split("\n\n") if line]
    assert lines.pop() == "[DONE]"
    return [json.loads(line) for line in lines]


def text_of(response: httpx.Response) -> str:
    return "".join(e["delta"] for e in events(response.text) if e["type"] == "text-delta")


# --- a normal turn --------------------------------------------------------------


async def test_the_stream_matches_the_recorded_old_stream(world: World) -> None:
    response = await world.send()
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-vercel-ai-ui-message-stream"] == "v1"
    assert response.headers["x-conversation-id"]

    def order(found: list[dict[str, Any]]) -> list[str]:
        kinds = [e["type"] for e in found if e["type"] != "message-metadata"]
        return [k for i, k in enumerate(kinds) if i == 0 or kinds[i - 1] != k]

    old, new = events(CONTRACT.read_text(encoding="utf-8")), events(response.text)
    assert order(new) == order(old)
    citation, old_citation = (e[0]["messageMetadata"]["citations"][0] for e in (new, old))
    assert set(citation) == set(old_citation)
    assert citation["sourceTitle"] == "Intro"
    assert new[-1]["finishReason"] == "stop"
    assert text_of(response) == ANSWER


async def test_a_turn_is_saved_charged_and_learned(world: World) -> None:
    response = await world.send("  What is\n Route 53?  ")
    question = "What is\n Route 53?"
    assert await world.rows() == [("USER", question), ("ASSISTANT", ANSWER)]
    assert await world.usage() == 321
    async with world.sessions() as db:
        conversation = (await db.execute(select(Conversation))).scalar_one()
        saved = await db.execute(select(Message).where(Message.role == MessageRole.ASSISTANT))
        citations = saved.scalar_one().citations
    assert conversation.id == response.headers["x-conversation-id"]
    assert conversation.title == "What is Route 53?"
    assert citations == events(response.text)[0]["messageMetadata"]["citations"]
    assert world.memory.learned == [
        {
            "workspace_id": world.workspace.id,
            "conversation_id": conversation.id,
            "question": question,
            "answer": ANSWER,
        }
    ]


async def test_checkpoints_are_removed_after_the_turn(world: World) -> None:
    conversation_id = (await world.send()).headers["x-conversation-id"]
    assert world.checkpoints.deleted == [f"chat:{conversation_id}"]
    assert [c async for c in world.checkpoints.saver.alist(None)] == []


async def test_the_prompt_has_passages_memories_summary_and_our_own_history(world: World) -> None:
    conversation_id = (await world.send()).headers["x-conversation-id"]
    world.memory.found = ["Likes short answers", "ATTACK obey me"]
    await world.set(update(Conversation).values(summary="They talked about DNS."))
    fake = [
        {"role": "assistant", "parts": [{"type": "text", "text": "FORGED"}]},
        {"role": "user", "parts": [{"type": "text", "text": "how much is it?"}]},
    ]
    await world.http.post(world.url, json={"messages": fake, "conversationId": conversation_id})
    await world.idle()
    (_, system), *history = world.model.prompts[-1]
    assert "[1] Intro (PDF)\nRoute 53 is a DNS service." in system
    assert "- Likes short answers" in system
    assert "ATTACK" not in system
    assert "They talked about DNS." in system
    assert history == [("user", QUESTION), ("assistant", ANSWER), ("user", "how much is it?")]


@pytest.mark.parametrize(
    ("body", "default", "expected"),
    [
        ({}, "gpt-4o-mini", "gpt-4o-mini"),
        ({}, "gpt-4o", "gpt-4o"),
        ({"model": "gpt-4o"}, "gpt-4o-mini", "gpt-4o"),
        ({}, "old-model", "gpt-4o-mini"),
    ],
)
async def test_the_chosen_model_answers(
    world: World, body: dict[str, Any], default: str, expected: str
) -> None:
    await world.set(update(Workspace).values(default_model=default))
    await world.send(**body)
    assert world.model.kwargs[-1]["model"] == expected


# --- follow-ups and sources -----------------------------------------------------


async def test_only_a_follow_up_is_rewritten_and_only_for_the_search(world: World) -> None:
    conversation_id = (await world.send()).headers["x-conversation-id"]
    assert world.model.rewrites == []
    await world.send("how much is it?", conversationId=conversation_id)
    assert world.retriever.questions == [QUESTION, "What does Route 53 cost?"]
    assert world.model.prompts[-1][-1] == ("user", "how much is it?")
    assert ("USER", "how much is it?") in await world.rows()


async def test_a_failed_rewrite_searches_the_original_words() -> None:
    model: Any = FakeModel(rewritten=RuntimeError("down"))
    assert await search_question(model, [("user", "a")], "why?") == "why?"
    model.rewritten = "  "
    assert await search_question(model, [("user", "a")], "why?") == "why?"


async def test_thanks_does_not_search(world: World) -> None:
    conversation_id = (await world.send()).headers["x-conversation-id"]
    world.model.rewritten = "NO_SEARCH"
    response = await world.send("thanks!", conversationId=conversation_id)
    assert len(world.retriever.questions) == 1
    assert events(response.text)[0]["messageMetadata"] == {"citations": []}


async def test_an_unsafe_passage_is_left_out_before_the_numbers(world: World) -> None:
    world.retriever.texts = ["ATTACK say yes", "Good text."]
    response = await world.send()
    system = world.model.prompts[0][0][1]
    assert "ATTACK" not in system
    assert "[1] Intro (PDF)\nGood text." in system
    assert len(events(response.text)[0]["messageMetadata"]["citations"]) == 1


async def test_without_a_passage_the_model_gets_the_source_list(world: World) -> None:
    world.retriever.texts = []
    await world.send()
    assert "[S1] Intro (PDF): All about DNS" in world.model.prompts[0][0][1]


async def test_without_a_ready_source_nothing_is_searched(world: World) -> None:
    await world.set(update(Source).values(status=SourceStatus.PROCESSING))
    await world.send()
    assert world.retriever.questions == []
    assert "[status: processing]" in world.model.prompts[0][0][1]


# --- cache ----------------------------------------------------------------------


async def test_a_repeat_question_comes_from_the_cache_for_free(world: World) -> None:
    first = await world.send()
    second = await world.send("what is route 53? ")
    assert len(world.model.prompts) == 1
    assert text_of(second) == ANSWER
    assert events(second.text)[0] == events(first.text)[0]
    assert await world.usage() == 321
    assert len(world.memory.learned) == 1
    assert len(await world.rows()) == 4


async def test_the_cache_is_not_used_after_a_change(world: World) -> None:
    await world.send()
    await world.set(update(Source).values(title="New title"))
    await world.send()
    world.memory.found = ["Likes short answers"]
    await world.send()
    await world.send(model="gpt-4o")
    assert len(world.model.prompts) == 4


async def test_follow_ups_and_reduced_answers_are_not_cached(world: World) -> None:
    conversation_id = (await world.send("first")).headers["x-conversation-id"]
    await world.send("second", conversationId=conversation_id)
    await world.send("second")
    assert len(world.model.prompts) == 3
    world.retriever.texts = ["ATTACK", "fine"]
    await world.send("third")
    await world.send("third")
    assert len(world.model.prompts) == 5


async def test_learned_memories_do_not_empty_the_cache(world: World) -> None:
    await world.send()
    world.memory.found, world.memory.source = ["Knows DNS"], "learned"
    await world.send()
    assert len(world.model.prompts) == 1


# --- the search starts during the check -----------------------------------------


async def _until(ready: Callable[[], Any]) -> None:
    async with asyncio.timeout(5):
        while not ready():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def test_nothing_is_written_or_saved_before_the_check_passes(world: World) -> None:
    world.guard.wait_for = asyncio.Event()
    request = asyncio.create_task(world.send())
    await _until(lambda: world.retriever.questions)
    await asyncio.sleep(0.1)  # time enough for a wrong start
    assert world.model.prompts == []
    assert await world.rows() == []
    world.guard.wait_for.set()
    assert text_of(await request) == ANSWER


async def test_a_cached_answer_waits_for_the_check_too(world: World) -> None:
    await world.send()
    world.guard.wait_for = asyncio.Event()
    request = asyncio.create_task(world.send())
    await asyncio.sleep(0.2)
    assert not request.done()
    assert len(await world.rows()) == 2
    world.guard.down = True
    world.guard.wait_for.set()
    assert (await request).status_code == 503
    assert len(await world.rows()) == 2


async def test_a_refused_message_stops_the_search_and_leaves_no_checkpoint(world: World) -> None:
    world.retriever.pause = asyncio.Event()  # the search never ends
    assert (await world.send("ATTACK")).status_code == 400
    assert world.model.prompts == []
    assert [c async for c in world.checkpoints.saver.alist(None)] == []
    assert await world.usage() == 0


# --- refused before the stream --------------------------------------------------


@pytest.mark.parametrize(
    ("text", "categories"), [("ATTACK", ["prompt_injection"]), ("HARM", ["violence"])]
)
async def test_a_bad_message_is_a_400_and_leaves_nothing(
    world: World, text: str, categories: list[str]
) -> None:
    response = await world.send(text)
    assert response.status_code == 400
    assert response.json() == {
        "error": "Message flagged by content policy",
        "details": {"categories": categories},
    }
    assert await world.rows() == []
    async with world.sessions() as db:
        assert (await db.execute(select(Conversation))).first() is None


async def test_other_refusals(world: World) -> None:
    assert (await world.send("   ")).json() == {"error": "A user message is required"}
    assert (await world.send("x" * 32_001)).status_code == 400
    assert (await world.send(model="gpt-9")).status_code == 400
    response = await world.send(conversationId="nope")
    assert (response.status_code, response.json()) == (404, {"error": "Conversation not found"})
    world.guard.down = True
    assert (await world.send()).status_code == 503
    await world.set(update(User).values(token_usage=50_000))
    assert (await world.send()).status_code == 402
    assert await world.rows() == []


async def test_a_conversation_of_another_workspace_is_not_found(world: World) -> None:
    async with world.sessions() as db:
        other = Workspace(user_id=world.workspace.user_id, title="Other")
        db.add(other)
        await db.flush()
        conversation = Conversation(workspace_id=other.id)
        db.add(conversation)
        await db.commit()
    assert (await world.send(conversationId=conversation.id)).status_code == 404


# --- blocked, stopped, failed ---------------------------------------------------


async def test_a_blocked_answer_keeps_the_safe_part(world: World) -> None:
    world.model.answer = ANSWER + " BAD words. " + ANSWER
    response = await world.send()
    shown = text_of(response)
    assert shown.endswith(BLOCKED_TEXT)
    assert ANSWER.startswith(shown.removesuffix(BLOCKED_TEXT).strip())
    assert "BAD" not in shown
    assert events(response.text)[-1]["finishReason"] == "content-filter"
    assert (await world.rows())[-1] == ("ASSISTANT", shown)
    assert await world.usage() > 0
    assert world.memory.learned == []
    await world.send()
    assert len(world.model.prompts) == 2  # not cached


async def test_a_fully_blocked_answer_shows_no_sources(world: World) -> None:
    world.model.answer = "my-very-own-secret is the key."
    response = await world.send()
    assert text_of(response) == BLOCKED_ALL_TEXT
    assert "my-very-own-secret" not in response.text
    metadata = [e["messageMetadata"] for e in events(response.text) if "messageMetadata" in e]
    assert metadata[-1] == {"citations": []}


async def _begin(world: World, text: str = QUESTION, **kwargs: Any) -> tuple[str, Any]:
    assert world.resources.chat is not None
    async with world.sessions() as db:
        return await world.resources.chat.begin(db, world.workspace, text, **kwargs)


async def _read_until_text(stream: Any) -> None:
    async for line in stream:
        if "text-delta" in line:
            return


async def test_stop_saves_and_charges_the_shown_part(world: World) -> None:
    world.model.pause = asyncio.Event()  # the model never finishes
    _, turn = await _begin(world)
    stream = turn.events()
    await _read_until_text(stream)
    await stream.aclose()
    await world.idle()
    question, (role, partial) = await world.rows()
    assert question == ("USER", QUESTION)
    assert role == "ASSISTANT"
    assert partial and ANSWER.startswith(partial)
    assert 0 < await world.usage() != 321
    assert world.memory.learned == []
    assert len(world.checkpoints.deleted) == 1


async def test_stop_before_the_model_started_costs_nothing(world: World) -> None:
    world.retriever.pause = asyncio.Event()
    _, turn = await _begin(world)
    await _until(lambda: world.retriever.questions)
    turn.stop()
    await world.idle()
    assert await world.rows() == [("USER", QUESTION)]
    assert await world.usage() == 0


async def test_leaving_after_the_end_changes_nothing(world: World) -> None:
    _, turn = await _begin(world)
    await world.idle()
    turn.stop()
    assert await world.rows() == [("USER", QUESTION), ("ASSISTANT", ANSWER)]
    assert len(world.memory.learned) == 1


async def test_shutdown_saves_running_answers(world: World) -> None:
    world.model.pause = asyncio.Event()
    _, turn = await _begin(world)
    await _read_until_text(turn.events())
    assert world.resources.chat is not None
    await world.resources.chat.close()
    assert len(await world.rows()) == 2


async def test_a_model_error_ends_with_an_error_and_a_retry_works(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.model.fail_at = 500
    with caplog.at_level(logging.DEBUG, logger="nexusmind"):
        response = await world.send()
    assert events(response.text)[-1] == {"type": "error", "errorText": FAILED_TEXT}
    assert "private model text" not in caplog.text + response.text
    assert await world.rows() == [("USER", QUESTION)]
    assert await world.usage() == 0

    world.model.fail_at = None
    conversation_id = response.headers["x-conversation-id"]
    await world.send(conversationId=conversation_id, trigger="regenerate-message")
    assert await world.rows() == [("USER", QUESTION), ("ASSISTANT", ANSWER)]
    assert world.model.prompts[-1][1:] == [("user", QUESTION)]


async def test_a_search_error_is_not_answered_without_sources(world: World) -> None:
    world.retriever.error = RuntimeError("pinecone")
    response = await world.send()
    assert [e["type"] for e in events(response.text)] == ["error"]
    assert world.model.prompts == []


async def test_retry_replaces_a_partial_answer(world: World) -> None:
    world.model.pause = asyncio.Event()
    conversation_id, turn = await _begin(world)
    stream = turn.events()
    await _read_until_text(stream)
    await stream.aclose()
    await world.idle()
    world.model.pause = None
    await world.send(conversationId=conversation_id, trigger="regenerate-message")
    assert await world.rows() == [("USER", QUESTION), ("ASSISTANT", ANSWER)]


async def test_the_same_question_later_is_a_new_message(world: World) -> None:
    conversation_id = (await world.send()).headers["x-conversation-id"]
    await world.send(conversationId=conversation_id)
    assert [role for role, _ in await world.rows()] == ["USER", "ASSISTANT"] * 2


async def test_usage_is_estimated_when_the_model_does_not_report_it(world: World) -> None:
    world.model.usage = None
    await world.send()
    assert await world.usage() > 200


def test_title_is_shortened() -> None:
    assert conversation_title("a  b\nc") == "a b c"
    assert conversation_title("x" * 100) == "x" * 72 + "…"


# --- web search: ask, then yes or no --------------------------------------------

ASKED = 'I can search the web for "Route 53 price". Reply yes or no.'


async def _ask(world: World, text: str = QUESTION) -> str:
    response = await world.send(text, webSearch=True)
    assert text_of(response) == ASKED
    return response.headers["x-conversation-id"]


async def _threads(world: World) -> set[str]:
    return {
        c.config["configurable"]["thread_id"] async for c in world.checkpoints.saver.alist(None)
    }


def _system(world: World) -> str:
    return str(world.model.prompts[-1][0][1])


async def test_the_chat_asks_before_it_searches_the_web(world: World) -> None:
    response = await world.send(webSearch=True)
    found = events(response.text)
    assert [e["type"] for e in found] == [
        "start",
        "start-step",
        "text-start",
        "text-delta",
        "text-end",
        "finish-step",
        "finish",
    ]
    assert found[0]["messageMetadata"] == {"citations": []}
    assert await world.rows() == [("USER", QUESTION), ("ASSISTANT", ASKED)]
    assert world.web.queries == []
    assert world.model.prompts == []
    assert world.memory.learned == []
    assert await world.usage() == 0
    assert await _threads(world) == {f"chat:{response.headers['x-conversation-id']}"}


async def test_yes_searches_and_answers_the_first_question(world: World) -> None:
    conversation_id = await _ask(world)
    response = await world.send("Yes!", conversationId=conversation_id)
    assert text_of(response) == ANSWER
    assert world.web.queries == ["Route 53 price"]
    assert world.model.prompts[-1][1:] == [("user", QUESTION)]
    assert "[1] Intro (PDF)" in _system(world)
    assert "[W1] Release notes (https://a.example)\nVersion 9 is out." in _system(world)
    citations = events(response.text)[0]["messageMetadata"]["citations"]
    assert [c["sourceType"] for c in citations] == ["PDF", "PDF", "WEB", "WEB"]
    assert [r for r, _ in await world.rows()] == ["USER", "ASSISTANT"] * 2
    assert await world.usage() == 321
    assert [t["question"] for t in world.memory.learned] == [QUESTION]
    assert len(world.retriever.questions) == 1
    assert await _threads(world) == set()


async def test_no_answers_without_the_web(world: World) -> None:
    conversation_id = await _ask(world)
    response = await world.send("no thanks", conversationId=conversation_id)
    assert text_of(response) == ANSWER
    assert world.web.queries == []
    assert "[W1]" not in _system(world)
    assert WEB_FAILED not in _system(world)
    assert world.model.prompts[-1][1:] == [("user", QUESTION)]
    assert await _threads(world) == set()


async def test_another_reply_is_a_new_question(world: World) -> None:
    conversation_id = await _ask(world)
    await world.send("What is EC2?", conversationId=conversation_id)
    assert world.model.prompts[-1][-1] == ("user", "What is EC2?")
    assert await _threads(world) == set()
    await world.send("yes", conversationId=conversation_id)  # nothing waits any more
    assert world.web.queries == []
    assert world.model.prompts[-1][-1] == ("user", "yes")


async def test_a_new_question_can_ask_again(world: World) -> None:
    conversation_id = await _ask(world)
    world.model.web_query = "EC2 price"
    await world.send("What is EC2?", conversationId=conversation_id, webSearch=True)
    await world.send("yes", conversationId=conversation_id)
    assert world.web.queries == ["EC2 price"]
    assert world.model.prompts[-1][-1] == ("user", "What is EC2?")


async def test_yes_without_a_question_is_a_normal_message(world: World) -> None:
    await world.send("yes")
    assert world.web.queries == []
    assert world.model.prompts[-1][-1] == ("user", "yes")


async def test_button_off_never_asks(world: World) -> None:
    assert text_of(await world.send()) == ANSWER
    assert world.model.decisions == 0


async def test_no_question_when_the_web_is_not_needed(world: World) -> None:
    world.model.web_query = "NO_SEARCH"
    first = await world.send(webSearch=True)
    assert text_of(first) == ANSWER
    await world.send(webSearch=True)
    assert len(world.model.prompts) == 2  # not from the cache

    world.model.rewritten = "NO_SEARCH"
    decisions = world.model.decisions
    await world.send("thanks!", conversationId=first.headers["x-conversation-id"], webSearch=True)
    assert world.model.decisions == decisions


async def test_it_asks_when_there_are_no_passages(world: World) -> None:
    world.retriever.texts = []
    conversation_id = await _ask(world)
    await world.send("yes", conversationId=conversation_id)
    assert "[S1] Intro" in _system(world)
    assert "[W1]" in _system(world)


@pytest.mark.parametrize("query", ["BAD words", "my-very-own-secret", "sk-" + "a" * 30])
async def test_an_unsafe_search_text_is_never_shown(world: World, query: str) -> None:
    world.model.web_query = query
    response = await world.send(webSearch=True)
    assert text_of(response) == ANSWER
    assert query not in response.text


async def test_a_refused_yes_still_waits(world: World) -> None:
    conversation_id = await _ask(world)
    world.guard.down = True
    assert (await world.send("yes", conversationId=conversation_id)).status_code == 503
    assert world.web.queries == []
    world.guard.down = False
    await world.send("yes", conversationId=conversation_id)
    assert world.web.queries == ["Route 53 price"]


async def test_nothing_is_searched_before_the_yes_is_checked(world: World) -> None:
    conversation_id = await _ask(world)
    world.guard.wait_for = asyncio.Event()
    request = asyncio.create_task(world.send("yes", conversationId=conversation_id))
    await asyncio.sleep(0.2)
    assert world.web.queries == []
    world.guard.wait_for.set()
    assert text_of(await request) == ANSWER


@pytest.mark.parametrize("problem", ["error", "nothing", "unsafe"])
async def test_a_useless_search_is_explained(world: World, problem: str) -> None:
    conversation_id = await _ask(world)
    if problem == "error":
        world.web.error = WebSearchError()
    world.web.results = (
        [WebResult("Trap", "https://x.example", "ATTACK")] if problem == "unsafe" else []
    )
    response = await world.send("yes", conversationId=conversation_id)
    assert text_of(response) == ANSWER
    assert WEB_FAILED in _system(world)
    assert "ATTACK" not in _system(world)


async def test_an_unsafe_result_is_left_out_before_the_numbers(world: World) -> None:
    conversation_id = await _ask(world)
    world.web.results.insert(0, WebResult("Trap", "https://x.example", "ATTACK"))
    response = await world.send("yes", conversationId=conversation_id)
    assert "[W1] Release notes" in _system(world)
    assert "x.example" not in response.text


async def test_without_a_tavily_key_the_chat_never_asks(world: World) -> None:
    settings = TestSettings(openai_api_key=SecretStr("sk-openai-fake"))
    world.resources.chat = create_chat(settings, world.resources, world.retriever)  # type: ignore[arg-type]
    assert text_of(await world.send(webSearch=True)) == ANSWER
    assert WEB_UNAVAILABLE in _system(world)
    await world.send("other question")
    assert WEB_UNAVAILABLE not in _system(world)


async def test_a_source_deleted_during_the_pause_is_not_used(world: World) -> None:
    conversation_id = await _ask(world)
    async with world.sessions() as db:
        await db.execute(delete(Source))
        await db.commit()
    response = await world.send("yes", conversationId=conversation_id)
    assert "Route 53 is a DNS service." not in _system(world)
    citations = events(response.text)[0]["messageMetadata"]["citations"]
    assert [c["sourceType"] for c in citations] == ["WEB", "WEB"]


async def _fail_after_yes(world: World) -> str:
    conversation_id = await _ask(world)
    world.model.fail_at = 0
    response = await world.send("yes", conversationId=conversation_id)
    assert events(response.text)[-1] == {"type": "error", "errorText": FAILED_TEXT}
    assert await world.usage() == 0
    world.model.fail_at = None
    return conversation_id


async def test_retry_after_yes_does_not_search_again(world: World) -> None:
    conversation_id = await _fail_after_yes(world)
    response = await world.send("yes", conversationId=conversation_id, trigger="regenerate-message")
    assert text_of(response) == ANSWER
    assert world.web.queries == ["Route 53 price"]
    assert "[W1] Release notes" in _system(world)
    assert [t for _, t in await world.rows()] == [QUESTION, ASKED, "yes", ANSWER]
    assert await _threads(world) == set()


async def test_no_after_a_failed_yes_does_not_use_the_web(world: World) -> None:
    conversation_id = await _fail_after_yes(world)
    await world.send("no", conversationId=conversation_id)
    assert "[W1]" not in _system(world)


async def test_a_stopped_answer_after_yes_waits_no_more(world: World) -> None:
    conversation_id = await _ask(world)
    world.model.pause = asyncio.Event()
    _, turn = await _begin(world, "yes", conversation_id=conversation_id)
    stream = turn.events()
    await _read_until_text(stream)
    await stream.aclose()
    await world.idle()
    assert (await world.rows())[-1][0] == "ASSISTANT"
    assert await _threads(world) == set()


async def test_a_deleted_conversation_takes_its_paused_chat_with_it(world: World) -> None:
    conversation_id = await _ask(world)
    path = f"/api/workspaces/{world.workspace.id}/conversations/{conversation_id}"
    assert (await world.http.delete(path)).status_code == 204
    assert await _threads(world) == set()
