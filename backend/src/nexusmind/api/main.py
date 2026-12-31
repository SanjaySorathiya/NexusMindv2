"""Entry point `nexusmind-api`: start the FastAPI app with uvicorn."""

import sys

import uvicorn

from nexusmind.core.config import get_settings
from nexusmind.core.logging import configure_logging


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    uvicorn.run(
        "nexusmind.api.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        # psycopg (chat checkpoints) does not work with the default loop of Windows.
        loop="nexusmind.core.aio:new_loop" if sys.platform == "win32" else "auto",
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
