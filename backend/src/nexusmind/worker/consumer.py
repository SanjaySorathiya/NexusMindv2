"""Kafka consumer loop: one event at a time, offset committed after the job is done.

At-least-once delivery: after a crash the same event comes again, so handlers must be
safe to repeat.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiokafka import AIOKafkaConsumer, ConsumerRebalanceListener
from aiokafka.errors import CommitFailedError, IllegalStateError

from nexusmind.core.config import Settings
from nexusmind.events.client import kafka_options

logger = logging.getLogger("nexusmind.worker.consumer")

POLL_MS = 1000
Handler = Callable[[bytes | None], Awaitable[None]]


def create_consumer(
    settings: Settings, max_job_seconds: float, *, group_suffix: str = ""
) -> AIOKafkaConsumer:
    """`group_suffix`: its own group for another kind of job, so they never wait on each other."""
    # Kafka must not take the partition away while a long job runs.
    max_job_ms = int((max_job_seconds + 60) * 1000)
    return AIOKafkaConsumer(
        **kafka_options(settings),
        group_id=settings.kafka_consumer_group + group_suffix,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        max_poll_interval_ms=max_job_ms,
        rebalance_timeout_ms=max_job_ms,
    )


class _WaitForJob(ConsumerRebalanceListener):  # type: ignore[misc]
    """Before partitions move to another consumer, let the running job finish and commit."""

    def __init__(self, busy: asyncio.Lock) -> None:
        self._busy = busy

    async def on_partitions_revoked(self, revoked: Any) -> None:
        async with self._busy:
            pass

    async def on_partitions_assigned(self, assigned: Any) -> None:
        return None


class ConsumerLoop:
    def __init__(
        self, consumer: Any, topics: list[str], handle: Handler, *, error_delay: float = 5.0
    ) -> None:
        self._consumer = consumer
        self._topics = topics
        self._handle = handle
        self._error_delay = error_delay
        self._busy = asyncio.Lock()

    async def run(self) -> None:
        """Run until cancelled. A cancelled job is not committed, so it runs again later."""
        self._consumer.subscribe(self._topics, listener=_WaitForJob(self._busy))
        try:
            await self._consumer.start()
            while True:
                async with self._busy:
                    ok = await self._step()
                if not ok:
                    await asyncio.sleep(self._error_delay)
        finally:
            await self._consumer.stop()

    async def _step(self) -> bool:
        batches = await self._consumer.getmany(timeout_ms=POLL_MS, max_records=1)
        for partition, messages in batches.items():
            for message in messages:
                try:
                    await self._handle(message.value)
                    await self._consumer.commit({partition: message.offset + 1})
                except (CommitFailedError, IllegalStateError):
                    logger.warning("Lost partition %s, its event will run again", partition)
                except Exception as exc:
                    logger.error(
                        "Event %s@%d not finished (%s), trying again",
                        partition,
                        message.offset,
                        type(exc).__name__,
                    )
                    with contextlib.suppress(IllegalStateError):  # partition moved away
                        self._consumer.seek(partition, message.offset)
                    return False
        return True
