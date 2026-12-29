"""Leave out source text that tries to command the assistant (indirect prompt injection)."""

import asyncio
import hashlib
import logging
from collections.abc import Callable, Sequence

from nexusmind.cache import Cache
from nexusmind.safety.guard import Guard, GuardError

logger = logging.getLogger("nexusmind.safety.passages")

CACHE_SECONDS = 30 * 24 * 3600  # the same text always gets the same answer


async def keep_safe[T](
    items: Sequence[T], text_of: Callable[[T], str], guard: Guard, cache: Cache | None
) -> list[T]:
    """The items whose text is safe, in the same order.

    `text_of` must return everything the prompt will show, also the title. An item that could
    not be checked is left out this time. Call this before the citation numbers are given.
    """

    async def is_safe(item: T) -> bool:
        text = text_of(item)
        key = None
        if cache is not None:
            digest = hashlib.sha256(text.encode()).hexdigest()
            key = cache.key("guard", guard.passage_version, digest)
            cached = await cache.get(key)
            if isinstance(cached, bool):
                return cached
        try:
            safe = not await guard.passage_is_attack(text)
        except GuardError:
            return False
        if cache is not None and key is not None:
            await cache.set(key, safe, CACHE_SECONDS)
        return safe

    verdicts = await asyncio.gather(*(is_safe(item) for item in items))
    if not all(verdicts):
        logger.warning("%d of %d passages left out", verdicts.count(False), len(verdicts))
    return [item for item, safe in zip(items, verdicts, strict=True) if safe]
