"""Create the Kafka topics. Safe to run many times (it never removes anything).

Run: `python -m nexusmind.events.setup`. Docker Compose runs it before `api` and `worker`.
"""

import asyncio
import logging
from typing import Any, Protocol

from aiokafka.admin import AIOKafkaAdminClient, NewPartitions, NewTopic
from aiokafka.errors import TopicAlreadyExistsError, for_code

from nexusmind.core.config import get_settings
from nexusmind.core.logging import configure_logging
from nexusmind.events.client import kafka_options
from nexusmind.events.topics import (
    CONVERSATION_SUMMARIZE,
    CONVERSATION_SUMMARIZE_DLQ,
    SOURCE_CREATED,
    SOURCE_CREATED_DLQ,
    SOURCE_STATUS,
)

logger = logging.getLogger("nexusmind.events.setup")


class Admin(Protocol):
    """The part of `AIOKafkaAdminClient` we use. Tests pass a fake."""

    async def describe_topics(self) -> list[dict[str, Any]]: ...
    async def create_topics(self, new_topics: list[NewTopic]) -> Any: ...
    async def create_partitions(self, topic_partitions: dict[str, NewPartitions]) -> Any: ...


async def ensure_topics(admin: Admin, *, partitions: int, replication: int) -> list[str]:
    """Create missing topics and add missing partitions. Returns the changed topic names."""
    wanted = {
        SOURCE_CREATED: partitions,
        SOURCE_STATUS: partitions,
        SOURCE_CREATED_DLQ: 1,
        CONVERSATION_SUMMARIZE: partitions,
        CONVERSATION_SUMMARIZE_DLQ: 1,
    }
    # Describe every topic: asking for a missing one by name can make the broker create it.
    existing = {t["topic"]: len(t["partitions"]) for t in await admin.describe_topics()}

    missing = [name for name in wanted if name not in existing]
    if missing:
        response = await admin.create_topics(
            [NewTopic(name, wanted[name], replication) for name in missing]
        )
        for name, code, *_ in response.topic_errors:  # reported by the library, not raised
            if code and for_code(code) is not TopicAlreadyExistsError:
                raise for_code(code)(f"Could not create topic {name}")

    small = [name for name, count in existing.items() if count < wanted.get(name, 0)]
    if small:
        await admin.create_partitions({name: NewPartitions(wanted[name]) for name in small})
    return missing + small


async def _amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    admin = AIOKafkaAdminClient(**kafka_options(settings))
    try:
        await admin.start()
        changed = await ensure_topics(
            admin,
            partitions=settings.kafka_topic_partitions,
            replication=settings.kafka_replication_factor,
        )
        logger.info("Kafka topics: %s", ", ".join(changed) if changed else "already there")
    finally:
        await admin.close()


if __name__ == "__main__":
    asyncio.run(_amain())
