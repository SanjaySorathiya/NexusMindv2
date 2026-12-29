"""Rolling summary: when it is due, what the model sees, retries, and the message window."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from ingestion_helpers import FakeProducer, Sessions
from nexusmind.conversations.summary import Summarizer, queue_summary_if_due, recent_messages
from nexusmind.db.models import Conversation, Message, MessageRole, User, Workspace
from nexusmind.events import CONVERSATION_SUMMARIZE, CONVERSATION_SUMMARIZE_DLQ
from nexusmind.worker.summary_jobs import SummaryJobs

START = datetime(2026, 1, 1, tzinfo=UTC)


class FakeModel:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def ainvoke(self, messages: list[tuple[str, str]]) -> AIMessage:
        self.prompts.append(messages[-1][1])
        reply = self.replies.pop(0) if self.replies else "The user asked things."
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply)


async def _conversation(sessions: Sessions, count: int) -> str:
    async with sessions() as db:
        user = User(name="Ada", email="ada@example.com", email_verified=True)
        db.add(user)
        await db.flush()
        workspace = Workspace(user_id=user.id, title="WS")
        db.add(workspace)
        await db.flush()
        conversation = Conversation(workspace_id=workspace.id, updated_at=START)
        db.add(conversation)
        await db.commit()
        conversation_id = conversation.id
    await _say(sessions, conversation_id, 0, count)
    return conversation_id


async def _say(sessions: Sessions, conversation_id: str, start: int, count: int) -> None:
    async with sessions() as db:
        for n in range(start, start + count):
            db.add(
                Message(
                    conversation_id=conversation_id,
                    role=MessageRole.ASSISTANT if n % 2 else MessageRole.USER,
                    content=f"message-{n}.",
                    created_at=START + timedelta(seconds=n),
                )
            )
        await db.commit()


async def _get(sessions: Sessions, conversation_id: str) -> Conversation:
    async with sessions() as db:
        row = await db.get(Conversation, conversation_id)
        assert row is not None
        return row


def _summarizer(sessions: Sessions, model: FakeModel) -> Summarizer:
    return Summarizer(sessions, model)  # type: ignore[arg-type]


async def test_first_summary_is_saved_without_moving_the_chat(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)
    model = FakeModel("  First summary.  ")
    assert await _summarizer(session_factory, model).run(conversation_id)
    row = await _get(session_factory, conversation_id)
    assert (row.summary, row.summary_message_count) == ("First summary.", 8)
    assert row.summarized_at is not None
    assert row.updated_at.replace(tzinfo=UTC) == START
    assert "USER: message-0." in model.prompts[0]
    assert "Previous summary" not in model.prompts[0]


async def test_next_summary_uses_the_old_one_and_new_messages_only(
    session_factory: Sessions,
) -> None:
    conversation_id = await _conversation(session_factory, 8)
    model = FakeModel("First summary.", "Second summary.")
    summarizer = _summarizer(session_factory, model)
    await summarizer.run(conversation_id)
    await _say(session_factory, conversation_id, 8, 8)
    assert await summarizer.run(conversation_id)
    row = await _get(session_factory, conversation_id)
    assert (row.summary, row.summary_message_count) == ("Second summary.", 16)
    assert "First summary." in model.prompts[1]
    assert "message-8." in model.prompts[1]
    assert "message-7." not in model.prompts[1]


async def test_a_repeated_event_does_not_call_the_model(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)
    model = FakeModel()
    summarizer = _summarizer(session_factory, model)
    assert await summarizer.run(conversation_id)
    assert not await summarizer.run(conversation_id)
    assert not await summarizer.run("deleted")
    assert len(model.prompts) == 1


async def test_two_runs_at_once_count_the_messages_once(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)

    class RacingModel(FakeModel):
        async def ainvoke(self, messages: list[tuple[str, str]]) -> AIMessage:
            await _summarizer(session_factory, FakeModel("Faster.")).run(conversation_id)
            return AIMessage(content="Slower.")

    assert not await _summarizer(session_factory, RacingModel()).run(conversation_id)
    row = await _get(session_factory, conversation_id)
    assert (row.summary, row.summary_message_count) == ("Faster.", 8)


async def test_a_long_backlog_is_done_in_parts(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 50)
    await _summarizer(session_factory, FakeModel()).run(conversation_id)
    assert (await _get(session_factory, conversation_id)).summary_message_count == 40


@pytest.mark.parametrize(("count", "due"), [(7, False), (8, True), (9, True)])
async def test_queued_when_eight_messages_are_not_covered(
    session_factory: Sessions, count: int, due: bool
) -> None:
    conversation_id = await _conversation(session_factory, count)
    producer = FakeProducer()
    async with session_factory() as db:
        assert await queue_summary_if_due(db, producer, conversation_id) is due
    events = producer.on(CONVERSATION_SUMMARIZE)
    assert [e["conversationId"] for e in events] == ([conversation_id] if due else [])


async def test_kafka_down_does_not_break_the_chat(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)
    async with session_factory() as db:
        assert not await queue_summary_if_due(db, None, conversation_id)


# --- worker job -----------------------------------------------------------------


async def _no_wait(_: float) -> None:
    return None


class Bench:
    def __init__(self, sessions: Sessions, model: FakeModel) -> None:
        self.producer = FakeProducer()
        self.waits: list[float] = []
        self.jobs = SummaryJobs(_summarizer(sessions, model), self.producer, sleep=self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)

    async def send(self, conversation_id: str) -> None:
        await self.jobs.handle(json.dumps({"conversationId": conversation_id}).encode())


async def test_job_retries_until_it_works(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)
    bench = Bench(session_factory, FakeModel(RuntimeError("down"), "", "Done."))
    await bench.send(conversation_id)
    assert (await _get(session_factory, conversation_id)).summary == "Done."
    assert bench.waits == [1, 2]
    assert bench.producer.sent == []


async def test_job_gives_up_after_four_tries(session_factory: Sessions) -> None:
    conversation_id = await _conversation(session_factory, 8)
    model = FakeModel(*[RuntimeError("private text")] * 9)
    bench = Bench(session_factory, model)
    await bench.send(conversation_id)
    [dead] = bench.producer.on(CONVERSATION_SUMMARIZE_DLQ)
    assert (dead["conversationId"], dead["attempts"]) == (conversation_id, 4)
    assert len(model.prompts) == 4
    assert "private text" not in json.dumps(dead)
    assert (await _get(session_factory, conversation_id)).summary is None


async def test_a_hanging_try_times_out() -> None:
    class Hanging:
        async def run(self, conversation_id: str) -> bool:
            await asyncio.sleep(60)
            return True

    producer = FakeProducer()
    jobs = SummaryJobs(Hanging(), producer, sleep=_no_wait)  # type: ignore[arg-type]
    jobs.attempt_timeout = 0.02
    await jobs.handle(b'{"conversationId": "c"}')
    assert producer.on(CONVERSATION_SUMMARIZE_DLQ)[0]["error"] == "TimeoutError"


@pytest.mark.parametrize("raw", [None, b"\xff", b"[]", b"{}", b'{"conversationId": 5}'])
async def test_unreadable_events_are_dead_lettered(
    session_factory: Sessions, raw: bytes | None
) -> None:
    bench = Bench(session_factory, FakeModel())
    await bench.jobs.handle(raw)
    assert len(bench.producer.on(CONVERSATION_SUMMARIZE_DLQ)) == 1


# --- message window -------------------------------------------------------------


@pytest.mark.parametrize(
    ("total", "summarized", "first"),
    [
        (20, 0, 0),  # no summary yet: everything
        (10, 8, 0),  # short chat
        (20, 16, 8),  # the last 12
        (30, 8, 8),  # late summary: also the messages it does not cover
    ],
)
def test_recent_messages(total: int, summarized: int, first: int) -> None:
    assert recent_messages(list(range(total)), summarized) == list(range(first, total))
