"""Consumer loop: commit after success, redelivery after an error. A fake Kafka consumer."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

from aiokafka import TopicPartition
from aiokafka.errors import CommitFailedError

from nexusmind.worker.consumer import ConsumerLoop

TP = TopicPartition("source.created", 0)


class FakeConsumer:
    """One partition with a position. `seek` moves it, like the real one."""

    def __init__(self, values: list[bytes]) -> None:
        self.values = values
        self.position = 0
        self.commits: list[int] = []
        self.commit_errors = 0
        self.listener: Any = None
        self.started = self.stopped = False

    def subscribe(self, topics: list[str], listener: Any) -> None:
        self.listener = listener

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def getmany(self, *, timeout_ms: int, max_records: int) -> dict[Any, list[Any]]:
        assert max_records == 1
        await asyncio.sleep(0)
        if self.position >= len(self.values):
            await asyncio.sleep(0.01)
            return {}
        offset = self.position
        self.position += 1
        return {TP: [SimpleNamespace(offset=offset, value=self.values[offset])]}

    async def commit(self, offsets: dict[Any, int]) -> None:
        if self.commit_errors:
            self.commit_errors -= 1
            raise CommitFailedError()
        self.commits.append(offsets[TP])

    def seek(self, partition: Any, offset: int) -> None:
        self.position = offset


async def run_for(
    consumer: FakeConsumer, handle: Callable[[bytes | None], Awaitable[None]], seconds: float = 0.1
) -> None:
    loop = ConsumerLoop(consumer, ["source.created"], handle, error_delay=0.01)
    task = asyncio.create_task(loop.run())
    await asyncio.sleep(seconds)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_commits_the_next_offset_after_each_event() -> None:
    consumer = FakeConsumer([b"a", b"b"])
    seen: list[tuple[bytes | None, int]] = []

    async def handle(value: bytes | None) -> None:
        seen.append((value, len(consumer.commits)))

    await run_for(consumer, handle)
    assert seen == [(b"a", 0), (b"b", 1)]
    assert consumer.commits == [1, 2]
    assert consumer.started and consumer.stopped


async def test_failed_event_is_not_committed_and_runs_again() -> None:
    consumer = FakeConsumer([b"a", b"b"])
    seen: list[bytes | None] = []

    async def handle(value: bytes | None) -> None:
        seen.append(value)
        if len(seen) == 1:
            raise ConnectionError("database down")

    await run_for(consumer, handle)
    assert seen == [b"a", b"a", b"b"]
    assert consumer.commits == [1, 2]


async def test_lost_partition_does_not_stop_the_loop() -> None:
    consumer = FakeConsumer([b"a", b"b"])
    consumer.commit_errors = 1
    seen: list[bytes | None] = []

    async def handle(value: bytes | None) -> None:
        seen.append(value)

    await run_for(consumer, handle)
    assert seen == [b"a", b"b"]
    assert consumer.commits == [2]


async def test_shutdown_during_a_job_does_not_commit() -> None:
    consumer = FakeConsumer([b"a"])

    async def handle(_: bytes | None) -> None:
        await asyncio.sleep(60)

    await run_for(consumer, handle)
    assert consumer.commits == []
    assert consumer.stopped


async def test_rebalance_waits_for_the_running_job() -> None:
    consumer = FakeConsumer([b"a"])
    release = asyncio.Event()

    async def handle(_: bytes | None) -> None:
        await release.wait()

    loop = ConsumerLoop(consumer, ["source.created"], handle)
    task = asyncio.create_task(loop.run())
    await asyncio.sleep(0.05)
    revoked = asyncio.create_task(consumer.listener.on_partitions_revoked([TP]))
    await asyncio.sleep(0.05)
    assert not revoked.done()
    release.set()
    await asyncio.wait_for(revoked, timeout=1)
    assert consumer.commits == [1]
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
