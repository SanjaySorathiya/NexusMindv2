"""Redis cache wrapper: every key has a prefix, a version and a TTL.

Key shape: `nexusmind:<version>:<namespace>:<part>:<part>`.
Change `CACHE_VERSION` to drop every cached value at once (old keys expire by TTL).

The cache never breaks a request. If Redis fails, a read is a miss and a write is
skipped. The error is logged.
"""

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger("nexusmind.cache")

KEY_PREFIX = "nexusmind"


class Cache:
    def __init__(self, redis: Redis, *, version: str, default_ttl_seconds: int) -> None:
        self._redis = redis
        self._version = version
        self._default_ttl = default_ttl_seconds

    def key(self, namespace: str, *parts: str) -> str:
        """Build a full key. `:` inside a part is not allowed, so keys stay unambiguous."""
        for part in (namespace, *parts):
            if not part or ":" in part:
                raise ValueError(f"Invalid cache key part: {part!r}")
        return ":".join([KEY_PREFIX, self._version, namespace, *parts])

    async def get(self, key: str) -> Any | None:
        """Return the cached JSON value, or None on a miss or a Redis error."""
        try:
            raw = await self._redis.get(key)
        except RedisError:
            logger.warning("Cache read failed for %s", key, exc_info=True)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            logger.warning("Cache value is not valid JSON for %s", key)
            return None

    async def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        """Store a JSON value. Always has a TTL. A Redis error is logged and ignored."""
        ttl = ttl_seconds if ttl_seconds is not None else self._default_ttl
        if ttl <= 0:
            raise ValueError("TTL must be greater than 0")
        try:
            await self._redis.set(key, json.dumps(value), ex=ttl)
        except RedisError:
            logger.warning("Cache write failed for %s", key, exc_info=True)

    async def delete(self, key: str) -> None:
        try:
            await self._redis.delete(key)
        except RedisError:
            logger.warning("Cache delete failed for %s", key, exc_info=True)

    async def get_or_set(
        self,
        key: str,
        compute: Callable[[], Awaitable[Any]],
        ttl_seconds: int | None = None,
    ) -> tuple[Any, bool]:
        """Return `(value, hit)`. On a miss, run `compute`, store the result, return it.

        `None` is never cached, because None means a miss.
        """
        cached = await self.get(key)
        if cached is not None:
            return cached, True
        value = await compute()
        if value is not None:
            await self.set(key, value, ttl_seconds)
        return value, False


def llm_cache_key(
    cache: Cache,
    *,
    workspace_id: str,
    question: str,
    source_version: str,
    model: str,
) -> str:
    """Key for a repeat LLM answer. Changes when the sources, the model or the question change.

    The question is hashed, so the key stays short and holds no user text.
    `source_version` should change whenever a source in the workspace changes.
    """
    digest = hashlib.sha256(question.strip().casefold().encode()).hexdigest()[:32]
    model_part = model.replace(":", "_").replace("/", "_")
    return cache.key("llm", workspace_id, source_version, model_part, digest)
