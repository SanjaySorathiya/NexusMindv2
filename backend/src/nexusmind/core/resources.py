"""Shared clients created at startup and closed at shutdown (used by the app lifespan)."""

import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from aiokafka import AIOKafkaProducer
from litellm.router import Router
from pinecone import Pinecone
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from nexusmind.cache import Cache
from nexusmind.core.config import Settings
from nexusmind.db.session import check_database, create_engine, create_session_factory
from nexusmind.llm import build_router
from nexusmind.vectorstore import VectorStore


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

    async def close(self) -> None:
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


def _kafka_ssl_context(settings: Settings) -> ssl.SSLContext | None:
    if settings.kafka_security_protocol != "SSL":
        return None
    context = ssl.create_default_context(
        cafile=settings.kafka_ssl_cafile or None,
    )
    if settings.kafka_ssl_certfile:
        context.load_cert_chain(
            certfile=settings.kafka_ssl_certfile,
            keyfile=settings.kafka_ssl_keyfile or None,
        )
    return context


async def open_resources(settings: Settings) -> AppResources:
    """Create all shared clients. Fails fast if a required key or a service is missing."""
    settings.require_service_keys()

    llm_router = build_router(settings)  # fails before any client is opened
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    engine = create_engine(settings.database_url)
    resources = AppResources(
        db_engine=engine,
        db_session_factory=create_session_factory(engine),
        http=httpx.AsyncClient(timeout=httpx.Timeout(settings.llm_timeout_seconds)),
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
    )
    try:
        assert resources.redis is not None  # noqa: S101
        await resources.redis.ping()
        await check_database(engine)

        producer = AIOKafkaProducer(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            security_protocol=settings.kafka_security_protocol,
            ssl_context=_kafka_ssl_context(settings),
        )
        await producer.start()
        resources.kafka_producer = producer
    except Exception:
        await resources.close()
        raise
    return resources


ResourceFactory = Callable[[Settings], Awaitable[AppResources]]
