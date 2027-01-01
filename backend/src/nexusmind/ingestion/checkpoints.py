"""Where the ingestion graph saves its progress: LangGraph checkpoints in Postgres.

The tables live in their own schema, `langgraph`, so Alembic does not see them.
Create them once with `python -m nexusmind.ingestion.checkpoints` (Docker Compose runs it
in the `migrate` service). Safe to run again.
"""

import logging
from typing import Any, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from nexusmind.core.aio import run_main
from nexusmind.core.config import Settings, get_settings
from nexusmind.core.logging import configure_logging

logger = logging.getLogger("nexusmind.ingestion.checkpoints")

SCHEMA = "langgraph"
THREAD_PREFIX = "ingest:"  # other graphs can share the tables with their own prefix
CHAT_THREAD_PREFIX = "chat:"  # a chat that waits for a yes or no


def thread_id(source_id: str) -> str:
    return f"{THREAD_PREFIX}{source_id}"


def psycopg_url(database_url: str) -> str:
    """The saver uses psycopg, the app uses asyncpg. Only the driver and `ssl` name differ."""
    url = make_url(database_url).set(drivername="postgresql")
    if "ssl" in url.query:
        mode = url.query["ssl"]
        url = url.difference_update_query(["ssl"]).update_query_dict({"sslmode": mode})
    return url.render_as_string(hide_password=False)


class Checkpoints(Protocol):
    """What the pipeline and the reaper need. Tests use an in-memory version."""

    @property
    def saver(self) -> BaseCheckpointSaver[Any]: ...
    async def thread_ids(self) -> set[str]: ...
    async def delete(self, thread_id: str) -> None: ...


class PostgresCheckpoints:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[DictRow]]) -> None:
        self._pool = pool
        self.saver = AsyncPostgresSaver(pool)

    @classmethod
    async def open(cls, settings: Settings) -> "PostgresCheckpoints":
        """Connect. Raises if Postgres is down."""
        pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            psycopg_url(settings.database_url),
            min_size=1,
            max_size=4,
            open=False,
            check=AsyncConnectionPool.check_connection,  # survives a Postgres restart
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
                "options": f"-c search_path={SCHEMA}",
            },
        )
        try:
            await pool.open(wait=True, timeout=15)
        except Exception:
            await pool.close()
            raise
        return cls(pool)

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        await self.saver.setup()

    async def thread_ids(self) -> set[str]:
        async with self._pool.connection() as conn:
            rows = await conn.execute("SELECT DISTINCT thread_id FROM checkpoints")
            return {row["thread_id"] for row in await rows.fetchall()}

    async def delete(self, thread_id: str) -> None:
        await self.saver.adelete_thread(thread_id)

    async def close(self) -> None:
        await self._pool.close()


async def _amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    checkpoints = await PostgresCheckpoints.open(settings)
    try:
        await checkpoints.setup()
        logger.info("Checkpoint tables are ready")
    finally:
        await checkpoints.close()


if __name__ == "__main__":
    run_main(_amain())
