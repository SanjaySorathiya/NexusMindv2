"""Cache tests. `fakeredis` stands in for Redis, so no server is needed."""

from unittest.mock import AsyncMock

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from nexusmind.cache import Cache, llm_cache_key


@pytest.fixture
def redis() -> fakeredis.FakeAsyncRedis:
    return fakeredis.FakeAsyncRedis(decode_responses=True)


@pytest.fixture
def cache(redis: fakeredis.FakeAsyncRedis) -> Cache:
    return Cache(redis, version="v1", default_ttl_seconds=60)


def test_key_has_prefix_and_version(cache: Cache) -> None:
    assert cache.key("llm", "ws1", "abc") == "nexusmind:v1:llm:ws1:abc"


def test_new_version_gives_new_keys(redis: fakeredis.FakeAsyncRedis) -> None:
    v1 = Cache(redis, version="v1", default_ttl_seconds=60)
    v2 = Cache(redis, version="v2", default_ttl_seconds=60)
    assert v1.key("llm", "x") != v2.key("llm", "x")


@pytest.mark.parametrize("bad", ["", "a:b"])
def test_key_rejects_bad_parts(cache: Cache, bad: str) -> None:
    with pytest.raises(ValueError):
        cache.key("llm", bad)


async def test_set_then_get_json(cache: Cache) -> None:
    key = cache.key("t", "1")
    await cache.set(key, {"answer": "hi", "n": [1, 2]})
    assert await cache.get(key) == {"answer": "hi", "n": [1, 2]}


async def test_miss_returns_none(cache: Cache) -> None:
    assert await cache.get(cache.key("t", "missing")) is None


async def test_default_ttl_is_set(cache: Cache, redis: fakeredis.FakeAsyncRedis) -> None:
    key = cache.key("t", "ttl")
    await cache.set(key, 1)
    assert 0 < await redis.ttl(key) <= 60


async def test_custom_ttl(cache: Cache, redis: fakeredis.FakeAsyncRedis) -> None:
    key = cache.key("t", "ttl2")
    await cache.set(key, 1, ttl_seconds=5)
    assert 0 < await redis.ttl(key) <= 5


async def test_zero_ttl_is_refused(cache: Cache) -> None:
    with pytest.raises(ValueError):
        await cache.set(cache.key("t", "x"), 1, ttl_seconds=0)


async def test_delete(cache: Cache) -> None:
    key = cache.key("t", "del")
    await cache.set(key, 1)
    await cache.delete(key)
    assert await cache.get(key) is None


async def test_get_or_set_computes_once(cache: Cache) -> None:
    compute = AsyncMock(return_value={"v": 1})
    key = cache.key("t", "gos")
    first = await cache.get_or_set(key, compute)
    second = await cache.get_or_set(key, compute)
    assert first == ({"v": 1}, False)
    assert second == ({"v": 1}, True)
    assert compute.await_count == 1


async def test_none_is_not_cached(cache: Cache) -> None:
    compute = AsyncMock(return_value=None)
    key = cache.key("t", "none")
    await cache.get_or_set(key, compute)
    await cache.get_or_set(key, compute)
    assert compute.await_count == 2


async def test_redis_down_does_not_break_requests(cache: Cache) -> None:
    broken = AsyncMock(side_effect=RedisConnectionError("down"))
    cache._redis = AsyncMock(get=broken, set=broken, delete=broken)  # noqa: SLF001
    key = cache.key("t", "down")
    assert await cache.get(key) is None
    await cache.set(key, 1)
    await cache.delete(key)
    compute = AsyncMock(return_value="fresh")
    assert await cache.get_or_set(key, compute) == ("fresh", False)


async def test_bad_json_is_a_miss(cache: Cache, redis: fakeredis.FakeAsyncRedis) -> None:
    key = cache.key("t", "bad")
    await redis.set(key, "{not json")
    assert await cache.get(key) is None


def _llm_key(cache: Cache, **overrides: str) -> str:
    args = {
        "workspace_id": "ws1",
        "question": "What is RAG?",
        "source_version": "s1",
        "model": "gpt-4o-mini",
    }
    return llm_cache_key(cache, **{**args, **overrides})


def test_llm_key_ignores_case_and_spaces(cache: Cache) -> None:
    assert _llm_key(cache) == _llm_key(cache, question="  what is rag? ")


@pytest.mark.parametrize(
    "change",
    [
        {"workspace_id": "ws2"},
        {"source_version": "s2"},
        {"model": "anthropic/x"},
        {"question": "Other"},
    ],
)
def test_llm_key_changes_with_inputs(cache: Cache, change: dict[str, str]) -> None:
    assert _llm_key(cache) != _llm_key(cache, **change)


def test_llm_key_holds_no_question_text(cache: Cache) -> None:
    assert "rag" not in _llm_key(cache).lower()
