"""Worker and entry point tests. No Kafka, Redis or Postgres needed."""

import asyncio
import contextlib
import os
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from nexusmind.api.main import main as api_main
from nexusmind.core.config import Settings, TestSettings
from nexusmind.core.resources import AppResources
from nexusmind.worker.healthcheck import is_healthy
from nexusmind.worker.main import main as worker_main
from nexusmind.worker.main import run_worker


def no_jobs(_: Settings, __: AppResources) -> list[Coroutine[Any, Any, None]]:
    return []


def beat_exists(settings: Settings) -> bool:
    return Path(settings.worker_heartbeat_file).exists()


def worker_settings(tmp_path: Path) -> Settings:
    return TestSettings(
        worker_heartbeat_file=str(tmp_path / "heartbeat"),
        worker_heartbeat_seconds=0.05,
    )


async def test_worker_beats_then_stops_and_closes_resources(tmp_path: Path) -> None:
    settings = worker_settings(tmp_path)
    closed = False

    class FakeResources(AppResources):
        async def close(self) -> None:
            nonlocal closed
            closed = True

    async def factory(_: Settings) -> AppResources:
        return FakeResources()

    stop = asyncio.Event()
    task = asyncio.create_task(run_worker(settings, stop, factory, no_jobs))
    await asyncio.sleep(0.2)
    assert beat_exists(settings)
    assert is_healthy(settings.worker_heartbeat_file, max_age_seconds=1)

    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert closed
    assert not beat_exists(settings)


async def test_worker_closes_resources_on_error(tmp_path: Path) -> None:
    settings = worker_settings(tmp_path)
    closed = False

    class FakeResources(AppResources):
        async def close(self) -> None:
            nonlocal closed
            closed = True

    async def factory(_: Settings) -> AppResources:
        return FakeResources()

    stop = asyncio.Event()
    task = asyncio.create_task(run_worker(settings, stop, factory, no_jobs))
    await asyncio.sleep(0.1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert closed


async def test_stop_cancels_running_jobs(tmp_path: Path) -> None:
    cancelled = False

    async def job() -> None:
        nonlocal cancelled
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled = True
            raise

    async def factory(_: Settings) -> AppResources:
        return AppResources()

    stop = asyncio.Event()
    settings = worker_settings(tmp_path)
    task = asyncio.create_task(run_worker(settings, stop, factory, lambda *_: [job()]))
    await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert cancelled


async def test_worker_exits_when_a_job_crashes(tmp_path: Path) -> None:
    """Docker then restarts it. A worker that only beats would look healthy forever."""

    async def job() -> None:
        raise RuntimeError("no broker")

    async def factory(_: Settings) -> AppResources:
        return AppResources()

    settings = worker_settings(tmp_path)
    with pytest.raises(RuntimeError, match="no broker"):
        await asyncio.wait_for(
            run_worker(settings, asyncio.Event(), factory, lambda *_: [job()]), timeout=2
        )
    assert not beat_exists(settings)


def test_healthcheck_missing_file(tmp_path: Path) -> None:
    assert not is_healthy(str(tmp_path / "nope"), max_age_seconds=10)


def test_healthcheck_old_file(tmp_path: Path) -> None:
    file = tmp_path / "beat"
    file.touch()
    old = time.time() - 100
    os.utime(file, (old, old))
    assert not is_healthy(str(file), max_age_seconds=15)


def test_entry_points_exist() -> None:
    assert callable(api_main)
    assert callable(worker_main)
