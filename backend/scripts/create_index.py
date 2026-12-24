"""Setup: create the Pinecone index `PINECONE_INDEX` if it is missing.

Run once from `backend/` (reads `backend/.env`):

    uv run python scripts/create_index.py

Safe to run again. It never changes or deletes an index, and refuses the v1 index.
"""

import sys

from pinecone import Pinecone

from nexusmind.core.config import get_settings
from nexusmind.vectorstore.index import ensure_index


def main() -> int:
    settings = get_settings()
    key = settings.pinecone_api_key.get_secret_value()
    if not key:
        print("FAILED: PINECONE_API_KEY is empty")
        return 1
    try:
        with Pinecone(api_key=key) as pinecone:
            created = ensure_index(pinecone, settings)
    except RuntimeError as exc:
        print(f"FAILED: {exc}")
        return 1
    state = "created" if created else "already exists, fields match"
    print(f"{settings.pinecone_index}: {state} (dimension {settings.embedding_dimension})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
