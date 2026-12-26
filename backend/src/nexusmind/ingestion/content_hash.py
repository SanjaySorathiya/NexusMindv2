"""Fingerprint of what was indexed for a source, to skip work that is already done.

The worker saves it as `contentHash` in the source metadata after indexing. It covers the
text and every setting that changes the vectors, so a new model or index means a new run.
"""

import hashlib
import json
from typing import Any

from nexusmind.core.config import Settings
from nexusmind.ingestion.chunking import CHUNK_OVERLAP_TOKENS, CHUNK_SIZE_TOKENS
from nexusmind.ingestion.extract import ExtractedContent

HASH_KEY = "contentHash"


def _digest(parts: list[Any]) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _index_settings(settings: Settings) -> list[Any]:
    return [
        CHUNK_SIZE_TOKENS,
        CHUNK_OVERLAP_TOKENS,
        settings.embedding_model,
        settings.embedding_dimension,
        settings.pinecone_index,
    ]


def settings_fingerprint(settings: Settings, version: int) -> str:
    """Saved with a checkpoint. A different value means its chunks and vectors are outdated."""
    return _digest([version, *_index_settings(settings)])


def content_hash(content: ExtractedContent, settings: Settings) -> str:
    return _digest([content.text, content.pages, *_index_settings(settings)])


def is_unchanged(metadata: dict[str, Any] | None, value: str) -> bool:
    return (metadata or {}).get(HASH_KEY) == value
