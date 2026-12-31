"""Shared clients created at startup and closed at shutdown (used by the app lifespan)."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
from aiokafka import AIOKafkaProducer
from litellm.router import Router
from pinecone import Pinecone
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from nexusmind.cache import Cache
from nexusmind.core.config import Settings
from nexusmind.db.session import check_database, create_engine, create_session_factory
from nexusmind.events.client import kafka_options
from nexusmind.llm import build_router
from nexusmind.memory import MemoryStore
from nexusmind.vectorstore import VectorStore

if TYPE_CHECKING:
    from nexusmind.chat import Chat
    from nexusmind.ingestion.checkpoints import PostgresCheckpoints
    from nexusmind.safety import Guard, Moderator


@dataclass
class AppResources:
    """Holds every shared client. Fields are None only in tests that do not need them."""

    http: httpx.AsyncClient | None = None
    redis: Redis | None = None
    kafka_producer: AIOKafkaProducer | None = None
    vectors: VectorStore | None = None
    db_engine: AsyncEngine | None = None
    db_session_factory: async_sessionmaker[AsyncSession] | None = None
    cache: Cache | None = None
    llm_router: Router | None = None
    memory: MemoryStore | None = None  # also None without MEM0_API_KEY
    guard: "Guard | None" = None  # api only
    moderator: "Moderator | None" = None  # api only
    checkpoints: "PostgresCheckpoints | None" = None
    chat: "Chat | None" = None  # api only

    async def close(self) -> None:
        if self.chat is not None:
            await self.chat.close()  # first: it still saves answers with the clients below
        if self.checkpoints is not None:
            await self.checkpoints.close()
        if self.kafka_producer is not None:
            await self.kafka_producer.stop()
        if self.redis is not None:
            await self.redis.aclose()
        if self.vectors is not None:
            self.vectors.close()
        if self.db_engine is not None:
            await self.db_engine.dispose()
        if self.http is not None:
            await self.http.aclose()


async def open_resources(settings: Settings) -> AppResources:
    """Create all shared clients. Fails fast if a required key or a service is missing."""
    settings.require_service_keys()

    llm_router = build_router(settings)  # fails before any client is opened
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    engine = create_engine(settings.database_url)
    http = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.llm_timeout_seconds),
        # The default is 5 s, so almost every chat message had to connect again.
        limits=httpx.Limits(max_keepalive_connections=20, keepalive_expiry=60),
    )
    mem0_key = settings.mem0_api_key.get_secret_value()
    resources = AppResources(
        db_engine=engine,
        db_session_factory=create_session_factory(engine),
        http=http,
        redis=redis,
        cache=Cache(
            redis,
            version=settings.cache_version,
            default_ttl_seconds=settings.cache_default_ttl_seconds,
        ),
        vectors=VectorStore(
            Pinecone(api_key=settings.pinecone_api_key.get_secret_value()),
            settings.pinecone_index,
        ),
        llm_router=llm_router,
        memory=MemoryStore(http, api_key=mem0_key, timeout=settings.mem0_timeout_seconds)
        if mem0_key
        else None,
    )
    try:
        assert resources.redis is not None  # noqa: S101
        await resources.redis.ping()
        await check_database(engine)

        producer = AIOKafkaProducer(**kafka_options(settings))
        await producer.start()
        resources.kafka_producer = producer
    except Exception:
        await resources.close()
        raise
    return resources


async def open_api_resources(settings: Settings) -> AppResources:
    """The shared clients plus the chat and its safety checks, which the worker does not need."""
    resources = await open_resources(settings)
    try:
        # Imported here: NeMo Guardrails takes about 3 s to load.
        from nexusmind.chat import create_chat
        from nexusmind.ingestion.checkpoints import PostgresCheckpoints
        from nexusmind.safety.guard import GatewayModel, Guard
        from nexusmind.safety.moderation import Moderator

        assert resources.llm_router is not None and resources.http is not None  # noqa: S101
        resources.guard = Guard(GatewayModel(resources.llm_router))
        resources.moderator = Moderator(
            resources.http,
            api_key=settings.openai_api_key.get_secret_value(),
            timeout=settings.moderation_timeout_seconds,
        )
        resources.checkpoints = await PostgresCheckpoints.open(settings)
        assert resources.vectors is not None  # noqa: S101
        await resources.vectors.connect()
        resources.chat = create_chat(settings, resources)
    except Exception:
        await resources.close()
        raise
    return resources


ResourceFactory = Callable[[Settings], Awaitable[AppResources]]
