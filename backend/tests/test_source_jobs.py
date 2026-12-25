"""One `source.created` event: retries, dead letter, status events. No Kafka needed."""

import asyncio
import json
from typing import Any

import pytest

from ingestion_helpers import WORKSPACE, FakeProducer, Rig, Sessions
from nexusmind.db.models import SourceStatus
from nexusmind.events import SOURCE_CREATED_DLQ, SOURCE_STATUS
from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.worker.source_jobs import RETRY_DELAYS, SourceJobs


class Bench:
    def __init__(self, sessions: Sessions, **overrides: Any) -> None:
        self.rig = Rig(sessions, **overrides)
        self.producer = FakeProducer()
        self.waits: list[float] = []
        self.jobs = SourceJobs(self.rig.pipeline, self.producer, sleep=self._sleep)

    async def _sleep(self, seconds: float) -> None:
        self.waits.append(seconds)

    async def send(self, source_id: str) -> None:
        body = {"eventId": "e-1", "sourceId": source_id, "workspaceId": WORKSPACE}
        await self.jobs.handle(json.dumps(body).encode())

    async def status(self, source_id: str) -> tuple[SourceStatus, str | None]:
        source = await self.rig.get(source_id)
        assert source is not None
        return source.status, (source.meta or {}).get("processingError")

    def statuses(self) -> list[str]:
        return [body["status"] for body in self.producer.on(SOURCE_STATUS)]


def test_backoff_doubles() -> None:
    assert RETRY_DELAYS == (1, 2, 4)


async def test_success_reports_processing_then_ready(session_factory: Sessions) -> None:
    bench = Bench(session_factory)
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert await bench.status(source_id) == (SourceStatus.READY, None)
    assert bench.statuses() == ["PROCESSING", "READY"]
    topic, key, body = bench.producer.sent[0]
    assert key == source_id
    assert (body["sourceId"], body["workspaceId"]) == (source_id, WORKSPACE)


async def test_temporary_error_is_retried_until_it_works(session_factory: Sessions) -> None:
    bench = Bench(session_factory)
    bench.rig.embeddings.failures = 3
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert (await bench.status(source_id))[0] == SourceStatus.READY
    assert bench.waits == [1, 2, 4]
    assert bench.statuses() == ["PROCESSING", "READY"]
    assert bench.producer.on(SOURCE_CREATED_DLQ) == []


async def test_after_all_tries_the_event_goes_to_the_dead_letter_topic(
    session_factory: Sessions,
) -> None:
    bench = Bench(session_factory)
    bench.rig.embeddings.failures = 99
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    message = "Could not create embeddings. Please retry."
    assert bench.rig.embeddings.calls == 4
    assert await bench.status(source_id) == (SourceStatus.FAILED, message)
    [dead] = bench.producer.on(SOURCE_CREATED_DLQ)
    assert dead["event"]["sourceId"] == source_id
    assert (dead["error"], dead["attempts"]) == (message, 4)
    assert bench.statuses() == ["PROCESSING", "FAILED"]
    assert bench.producer.on(SOURCE_STATUS)[-1]["error"] == message


async def test_permanent_error_fails_at_once(session_factory: Sessions) -> None:
    async def extract(*_: Any) -> ExtractedContent:
        raise ExtractionError("No transcript found for this video")

    bench = Bench(session_factory, extract=extract)
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert await bench.status(source_id) == (
        SourceStatus.FAILED,
        "No transcript found for this video",
    )
    assert bench.waits == []
    assert bench.producer.on(SOURCE_CREATED_DLQ) == []


async def test_unknown_error_gives_a_safe_message(session_factory: Sessions) -> None:
    async def extract(*_: Any) -> ExtractedContent:
        raise RuntimeError("secret detail")

    bench = Bench(session_factory, extract=extract)
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert (await bench.status(source_id))[1] == "Processing failed. Please retry."
    assert "secret" not in json.dumps(bench.producer.sent)


async def test_hanging_attempt_times_out(session_factory: Sessions) -> None:
    async def extract(*_: Any) -> ExtractedContent:
        await asyncio.sleep(60)
        raise AssertionError

    bench = Bench(session_factory, extract=extract)
    bench.jobs.attempt_timeout = 0.05
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert (await bench.status(source_id))[0] == SourceStatus.FAILED


async def test_repeated_event_is_skipped(session_factory: Sessions) -> None:
    bench = Bench(session_factory)
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    await bench.send(source_id)
    assert bench.rig.embeddings.calls == 1
    assert len(await bench.rig.chunks(source_id)) == 1
    assert bench.statuses() == ["PROCESSING", "READY"]


async def test_event_of_a_deleted_source_is_skipped(session_factory: Sessions) -> None:
    bench = Bench(session_factory)
    await bench.send("gone")
    assert bench.producer.sent == []


@pytest.mark.parametrize("raw", [None, b"", b"not json", b"[]", b'{"sourceId": 5}', b"\xff"])
async def test_unreadable_event_goes_to_the_dead_letter_topic(
    session_factory: Sessions, raw: bytes | None
) -> None:
    bench = Bench(session_factory)
    await bench.jobs.handle(raw)
    [dead] = bench.producer.on(SOURCE_CREATED_DLQ)
    assert dead["error"] == "Unreadable event"
    assert bench.waits == []


async def test_status_event_failure_does_not_stop_the_job(session_factory: Sessions) -> None:
    bench = Bench(session_factory)
    bench.producer.fail_topics = {SOURCE_STATUS}
    source_id = await bench.rig.add_source()
    await bench.send(source_id)
    assert (await bench.status(source_id))[0] == SourceStatus.READY


async def test_dead_letter_failure_is_raised_so_the_offset_is_not_committed(
    session_factory: Sessions,
) -> None:
    bench = Bench(session_factory)
    bench.rig.embeddings.failures = 99
    bench.producer.fail_topics = {SOURCE_CREATED_DLQ}
    source_id = await bench.rig.add_source()
    with pytest.raises(ConnectionError):
        await bench.send(source_id)
    assert (await bench.status(source_id))[0] == SourceStatus.PROCESSING
