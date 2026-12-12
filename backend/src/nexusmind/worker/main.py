"""Entry point `nexusmind-worker`: background service for Kafka jobs.

It shares the settings and the clients (database, Redis, Kafka, LLM) with the API.
Phase 4 adds the consumers here. For now it starts, shows it is alive and stops cleanly.
"""

import asyncio
import contextlib
import logging
import signal
from pathlib import Path

from nexusmind.core.config import Settings, get_settings
from nexusmind.core.logging import configure_logging
from nexusmind.core.resources import ResourceFactory, open_resources

logger = logging.getLogger("nexusmind.worker")


def touch_heartbeat(path: str) -> None:
    Path(path).touch()


def remove_heartbeat(path: str) -> None:
    Path(path).unlink(missing_ok=True)


async def run_worker(
    settings: Settings,
    stop: asyncio.Event,
    resource_factory: ResourceFactory = open_resources,
) -> None:
    """Run until `stop` is set. Always closes the shared clients."""
    resources = await resource_factory(settings)
    logger.info("Worker started")
    try:
        # Phase 4: start the Kafka consumers and the stale-job reaper here.
        while not stop.is_set():
            touch_heartbeat(settings.worker_heartbeat_file)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_heartbeat_seconds)
    finally:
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
        asyncio.run(_amain())


if __name__ == "__main__":
    main()
