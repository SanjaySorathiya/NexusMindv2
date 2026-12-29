"""Entry point `nexusmind-worker`: background service for Kafka jobs.

It shares the settings and the clients (database, Redis, Kafka, LLM) with the API.
It runs the `source.created` and `conversation.summarize` consumers and the stale-job reaper.
"""

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexusmind.conversations.summary import MAX_SUMMARY_TOKENS, Summarizer
from nexusmind.core.aio import run_main
from nexusmind.core.config import Settings, get_settings
from nexusmind.core.logging import configure_logging
from nexusmind.core.resources import AppResources, ResourceFactory, open_resources
from nexusmind.events import CONVERSATION_SUMMARIZE, SOURCE_CREATED
from nexusmind.ingestion.checkpoints import PostgresCheckpoints
from nexusmind.ingestion.pipeline import Pipeline
from nexusmind.llm import create_chat_model
from nexusmind.llm.embeddings import create_embedding_model
from nexusmind.worker.consumer import ConsumerLoop, create_consumer
from nexusmind.worker.reaper import Reaper
from nexusmind.worker.source_jobs import MAX_JOB_SECONDS, SourceJobs
from nexusmind.worker.summary_jobs import MAX_JOB_SECONDS as MAX_SUMMARY_SECONDS
from nexusmind.worker.summary_jobs import SummaryJobs

logger = logging.getLogger("nexusmind.worker")

Job = Coroutine[Any, Any, None]
JobFactory = Callable[[Settings, AppResources], list[Job]]


def touch_heartbeat(path: str) -> None:
    Path(path).touch()


def remove_heartbeat(path: str) -> None:
    Path(path).unlink(missing_ok=True)


@dataclass
class WorkerResources(AppResources):
    """The shared clients plus the checkpoint store, which only the worker needs."""

    checkpoints: PostgresCheckpoints | None = None

    async def close(self) -> None:
        if self.checkpoints is not None:
            await self.checkpoints.close()
        await super().close()


async def open_worker_resources(settings: Settings) -> WorkerResources:
    shared = await open_resources(settings)
    try:
        checkpoints = await PostgresCheckpoints.open(settings)
    except Exception:
        await shared.close()
        raise
    return WorkerResources(**vars(shared), checkpoints=checkpoints)


def create_jobs(settings: Settings, resources: AppResources) -> list[Job]:
    """The consumers and the reaper. Raises if a client or a setting is missing."""
    sessions, vectors = resources.db_session_factory, resources.vectors
    checkpoints = resources.checkpoints if isinstance(resources, WorkerResources) else None
    router = resources.llm_router
    if sessions is None or vectors is None or checkpoints is None or router is None:
        raise RuntimeError("The worker needs the database, Pinecone, the LLM and the checkpoints")
    pipeline = Pipeline(
        settings=settings,
        sessions=sessions,
        vectors=vectors,
        embeddings=create_embedding_model(settings, purpose="document"),
        checkpoints=checkpoints,
    )
    source_jobs = SourceJobs(pipeline, resources.kafka_producer)
    reaper = Reaper(
        sessions,
        resources.kafka_producer,
        stale_after=settings.stale_after_seconds,
        interval=settings.reaper_interval_seconds,
        checkpoints=checkpoints,
        checkpoint_ttl=settings.checkpoint_ttl_seconds,
    )
    consumers = [
        ConsumerLoop(
            create_consumer(settings, MAX_JOB_SECONDS), [SOURCE_CREATED], source_jobs.handle
        )
        for _ in range(settings.worker_concurrency)
    ]
    summarizer = Summarizer(
        sessions, create_chat_model(router, temperature=0, max_tokens=MAX_SUMMARY_TOKENS)
    )
    consumers.append(
        ConsumerLoop(
            create_consumer(settings, MAX_SUMMARY_SECONDS, group_suffix="-summaries"),
            [CONVERSATION_SUMMARIZE],
            SummaryJobs(summarizer, resources.kafka_producer).handle,
        )
    )
    return [*(consumer.run() for consumer in consumers), reaper.run()]


async def run_worker(
    settings: Settings,
    stop: asyncio.Event,
    resource_factory: ResourceFactory = open_worker_resources,
    job_factory: JobFactory = create_jobs,
) -> None:
    """Run until `stop` is set or a job loop crashes. Always closes the shared clients."""
    resources = await resource_factory(settings)
    tasks: list[asyncio.Task[Any]] = []
    try:
        tasks = [asyncio.create_task(job) for job in job_factory(settings, resources)]
        stopping = asyncio.create_task(stop.wait())
        tasks.append(stopping)
        logger.info("Worker started")
        while not stopping.done():
            touch_heartbeat(settings.worker_heartbeat_file)
            done, _ = await asyncio.wait(
                tasks,
                timeout=settings.worker_heartbeat_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                task.result()  # job loops never return: raise, so Docker restarts the worker
    finally:
        # A cancelled job is not committed. Kafka delivers its event again after the restart.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await resources.close()
        remove_heartbeat(settings.worker_heartbeat_file)
        logger.info("Worker stopped")


async def _amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Not supported on Windows. There, Ctrl+C raises KeyboardInterrupt instead.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await run_worker(settings, stop)


def main() -> None:
    with contextlib.suppress(KeyboardInterrupt):
        run_main(_amain())


if __name__ == "__main__":
    main()
