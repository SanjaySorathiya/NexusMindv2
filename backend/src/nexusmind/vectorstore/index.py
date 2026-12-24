"""The Pinecone index: its fields, and a safe "create if missing" for the setup script.

One document index holds both sides of hybrid search. We send the dense vector (OpenAI or
Jina). Pinecone makes the sparse vector from `chunk_text` with its hosted model, for stored
text and for questions. Fields cannot be changed after the index is created.
"""

from typing import Any

from pinecone import Pinecone, SchemaBuilder
from pinecone.exceptions import NotFoundException

from nexusmind.core.config import Settings

DENSE_FIELD = "embedding"
TEXT_FIELD = "chunk_text"
METRIC = "cosine"
SPARSE_MODEL = "pinecone-sparse-english-v0"
# The model default is 512, which would cut our chunks (up to 600 tokens). Allowed: 512 or 2048.
_SPARSE_PARAMETERS = {"max_tokens_per_sequence": 2048}

_V1_INDEX = "nexusmind"  # owned by the old app
_CREATE_TIMEOUT_SECONDS = 120


def index_schema(dimension: int) -> dict[str, Any]:
    """Metadata fields are not declared. Pinecone indexes them for filters on its own."""
    schema: dict[str, Any] = (
        SchemaBuilder()
        .add_dense_vector_field(DENSE_FIELD, dimension=dimension, metric=METRIC)
        .add_string_field(
            TEXT_FIELD,
            sparse_embed={
                "model": SPARSE_MODEL,
                "write_parameters": _SPARSE_PARAMETERS,
                "read_parameters": _SPARSE_PARAMETERS,
            },
        )
        .build()
    )
    return schema


def _matches(fields: dict[str, Any], dimension: int) -> bool:
    dense = fields.get(DENSE_FIELD)
    sparse = getattr(fields.get(TEXT_FIELD), "sparse_embed", None)
    return (
        getattr(dense, "dimension", None) == dimension
        and getattr(dense, "metric", None) == METRIC
        and getattr(sparse, "model", None) == SPARSE_MODEL
    )


def ensure_index(pinecone: Pinecone, settings: Settings) -> bool:
    """Create the index if it is missing. True when created, False when it was already right.

    Raises `RuntimeError` for the v1 index or an index with other fields. It never changes
    or deletes an index.
    """
    name = settings.pinecone_index
    if name == _V1_INDEX:
        raise RuntimeError(f"PINECONE_INDEX is '{name}', the v1 index. Use another name.")
    try:
        existing = pinecone.indexes.describe(name)
    except NotFoundException:
        pinecone.indexes.create(
            name=name,
            schema=index_schema(settings.embedding_dimension),
            deployment={"deployment_type": "managed", "cloud": "aws", "region": "us-east-1"},
            timeout=_CREATE_TIMEOUT_SECONDS,
        )
        return True
    if not _matches(dict(existing.schema.fields), settings.embedding_dimension):
        raise RuntimeError(
            f"Index '{name}' exists but does not match the settings (fields or dimension). "
            "Fields cannot be changed: use another PINECONE_INDEX, or delete this index in the "
            "Pinecone console if you do not need its data, then run this again."
        )
    return False
