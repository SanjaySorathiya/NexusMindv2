"""Publish JSON events to Kafka."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol


class EventProducer(Protocol):
    """The part of `AIOKafkaProducer` we use. Tests pass a fake."""

    async def send_and_wait(
        self, topic: str, value: bytes | None = None, key: bytes | None = None
    ) -> Any: ...


async def publish_json(
    producer: EventProducer | None, topic: str, key: str, payload: dict[str, Any]
) -> None:
    """Send one event and wait for the broker to accept it.

    The key keeps all events of one entity (for example a source id) in one partition, in order.
    Each event gets an `eventId` and `occurredAt` for tracing and duplicate checks.
    """
    if producer is None:
        raise RuntimeError("Kafka producer is not configured")
    body = {
        "eventId": str(uuid.uuid4()),
        "occurredAt": datetime.now(UTC).isoformat(),
        **payload,
    }
    await producer.send_and_wait(topic, value=json.dumps(body).encode(), key=key.encode())
