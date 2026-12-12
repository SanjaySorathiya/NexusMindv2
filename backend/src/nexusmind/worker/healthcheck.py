"""Docker healthcheck for the worker: `python -m nexusmind.worker.healthcheck`.

Exit code 0 if the heartbeat file is fresh, 1 if it is missing or old.
"""

import sys
import time
from pathlib import Path

from nexusmind.core.config import get_settings


def is_healthy(path: str, max_age_seconds: float) -> bool:
    file = Path(path)
    return file.exists() and (time.time() - file.stat().st_mtime) <= max_age_seconds


def main() -> int:
    settings = get_settings()
    # Allow three missed beats before the worker counts as unhealthy.
    healthy = is_healthy(settings.worker_heartbeat_file, settings.worker_heartbeat_seconds * 3)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
