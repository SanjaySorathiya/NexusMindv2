"""Publish JSON events to Kafka."""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from nexusmind.events.topics import SOURCE_STATUS

logger = logging.getLogger("nexusmind.events")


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


async def publish_status(
    producer: EventProducer | None,
    *,
    source_id: str,
    workspace_id: str,
    status: str,
    error: str | None = None,
) -> None:
    """Tell other services that a source changed. Best effort: Postgres holds the truth."""
    payload = {"sourceId": source_id, "workspaceId": workspace_id, "status": status}
    if error:
        payload["error"] = error
    try:
        await publish_json(producer, SOURCE_STATUS, key=source_id, payload=payload)
    except Exception as exc:
        logger.warning(
            "Status event %s for source %s not sent: %s", status, source_id, type(exc).__name__
        )
