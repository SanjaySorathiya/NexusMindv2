"""Handle one `source.created` event: run the pipeline, retry, dead letter, report status."""

import asyncio
import json
import logging
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from nexusmind.core.errors import AppError
from nexusmind.db.models import SourceStatus
from nexusmind.events import SOURCE_CREATED_DLQ, EventProducer, publish_json, publish_status
from nexusmind.ingestion.extractors.errors import ExtractionError, TemporaryExtractionError
from nexusmind.ingestion.pipeline import Pipeline

logger = logging.getLogger("nexusmind.worker.sources")

RETRY_DELAYS = (1, 2, 4)  # seconds: one try, then three retries
# Below the reaper threshold (5 minutes), so a running job never looks stale.
ATTEMPT_TIMEOUT_SECONDS = 240.0
# The longest one event can take. The consumer tells Kafka to wait this long.
MAX_JOB_SECONDS = ATTEMPT_TIMEOUT_SECONDS * (len(RETRY_DELAYS) + 1) + sum(RETRY_DELAYS)

GENERIC_ERROR = "Processing failed. Please retry."
_MAX_RAW_CHARS = 1000


def _parse(raw: bytes | None) -> dict[str, Any] | None:
    try:
        event = json.loads(raw or b"")
    except ValueError:  # bad JSON or bad UTF-8
        return None
    if not isinstance(event, dict):
        return None
    ids = (event.get("sourceId"), event.get("workspaceId"))
    return event if all(isinstance(value, str) and value for value in ids) else None


def describe_error(exc: BaseException) -> str:
    """Error type and code line. The message is left out: it can hold source text or keys."""
    frames = traceback.extract_tb(exc.__traceback__)
    place = f" at {frames[-1].filename}:{frames[-1].lineno}" if frames else ""
    return f"{type(exc).__name__}{place}"


class SourceJobs:
    def __init__(
        self,
        pipeline: Pipeline,
        producer: EventProducer | None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._pipeline = pipeline
        self._producer = producer
        self._sleep = sleep
        self.attempt_timeout = ATTEMPT_TIMEOUT_SECONDS

    async def handle(self, raw: bytes | None) -> None:
        """Returns when the event is done with, also when the source FAILED.

        Raises only when the outcome could not be saved (Kafka or Postgres down). The caller
        must then not commit the offset, so the event is delivered again.
        """
        event = _parse(raw)
        if event is None:
            logger.error("Unreadable event moved to %s", SOURCE_CREATED_DLQ)
            text = (raw or b"").decode(errors="replace")[:_MAX_RAW_CHARS]
            await self._dead_letter("unreadable", {"raw": text}, "Unreadable event", 0)
            return

        source_id: str = event["sourceId"]
        delays = iter(RETRY_DELAYS)
        attempt = 0
        while True:
            attempt += 1
            try:
                async with asyncio.timeout(self.attempt_timeout):
                    await self._attempt(event, first=attempt == 1)
                return
            except Exception as exc:
                message = exc.message if isinstance(exc, AppError) else GENERIC_ERROR
                logger.warning(
                    "Source %s, try %d failed: %s", source_id, attempt, describe_error(exc)
                )
                if isinstance(exc, ExtractionError) and not isinstance(
                    exc, TemporaryExtractionError
                ):
                    break  # the same input fails again
                delay = next(delays, None)
                if delay is None:
                    # Before FAILED: if this raises, the event comes back and is not lost.
                    await self._dead_letter(source_id, event, message, attempt)
                    break
                await self._sleep(delay)

        if await self._pipeline.fail(source_id, message):
            await self._report(event, SourceStatus.FAILED, message)

    async def _attempt(self, event: dict[str, Any], *, first: bool) -> None:
        source_id: str = event["sourceId"]
        if not await self._pipeline.start(source_id):
            logger.info("Source %s skipped (deleted or already finished)", source_id)
            return
        if first:
            await self._report(event, SourceStatus.PROCESSING)
        if await self._pipeline.run(source_id):
            logger.info("Source %s is ready", source_id)
            await self._report(event, SourceStatus.READY)

    async def _report(
        self, event: dict[str, Any], status: SourceStatus, error: str | None = None
    ) -> None:
        await publish_status(
            self._producer,
            source_id=event["sourceId"],
            workspace_id=event["workspaceId"],
            status=status.value,
            error=error,
        )

    async def _dead_letter(
        self, key: str, event: dict[str, Any], error: str, attempts: int
    ) -> None:
        await publish_json(
            self._producer,
            SOURCE_CREATED_DLQ,
            key=key,
            payload={"event": event, "error": error, "attempts": attempts},
        )
