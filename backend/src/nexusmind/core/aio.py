"""Start an asyncio program."""

import asyncio
import sys
from collections.abc import Coroutine
from typing import Any


def new_loop() -> asyncio.AbstractEventLoop:
    """The loop for uvicorn on Windows, see `run_main`."""
    return asyncio.SelectorEventLoop()


def run_main(main: Coroutine[Any, Any, None]) -> None:
    """Like `asyncio.run`. On Windows, psycopg does not work with the default event loop."""
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(main)
