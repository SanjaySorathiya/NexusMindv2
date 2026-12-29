"""Handle one `conversation.summarize` event: write the summary, retry, dead letter."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

from nexusmind.conversations.summary import Summarizer
from nexusmind.events import CONVERSATION_SUMMARIZE_DLQ, EventProducer, publish_json
from nexusmind.worker.source_jobs import describe_error

logger = logging.getLogger("nexusmind.worker.summaries")

RETRY_DELAYS = (1, 2, 4)  # seconds: one try, then three retries
ATTEMPT_TIMEOUT_SECONDS = 120.0
MAX_JOB_SECONDS = ATTEMPT_TIMEOUT_SECONDS * (len(RETRY_DELAYS) + 1) + sum(RETRY_DELAYS)


def _conversation_id(raw: bytes | None) -> str | None:
    try:
        event = json.loads(raw or b"")
    except ValueError:  # bad JSON or bad UTF-8
        return None
    value = event.get("conversationId") if isinstance(event, dict) else None
    return value if isinstance(value, str) and value else None


class SummaryJobs:
    def __init__(
        self,
        summarizer: Summarizer,
        producer: EventProducer | None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._summarizer = summarizer
        self._producer = producer
        self._sleep = sleep
        self.attempt_timeout = ATTEMPT_TIMEOUT_SECONDS

    async def handle(self, raw: bytes | None) -> None:
        """Raises only when the dead-letter event could not be sent. The event then comes back."""
        conversation_id = _conversation_id(raw)
        if conversation_id is None:
            logger.error("Unreadable event moved to %s", CONVERSATION_SUMMARIZE_DLQ)
            await self._dead_letter("unreadable", "Unreadable event", 0)
            return
        for attempt, delay in enumerate((*RETRY_DELAYS, None), start=1):
            try:
                async with asyncio.timeout(self.attempt_timeout):
                    await self._summarizer.run(conversation_id)
                return
            except Exception as exc:
                logger.warning(
                    "Summary of %s, try %d failed: %s",
                    conversation_id,
                    attempt,
                    describe_error(exc),
                )
                if delay is None:
                    # The chat still works. Its next turn asks for the summary again.
                    await self._dead_letter(conversation_id, type(exc).__name__, attempt)
                else:
                    await self._sleep(delay)

    async def _dead_letter(self, conversation_id: str, error: str, attempts: int) -> None:
        await publish_json(
            self._producer,
            CONVERSATION_SUMMARIZE_DLQ,
            key=conversation_id,
            payload={"conversationId": conversation_id, "error": error, "attempts": attempts},
        )
