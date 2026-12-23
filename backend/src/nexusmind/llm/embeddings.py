"""Embedding client: OpenAI by default, Jina behind `EMBEDDING_PROVIDER`.

Feature code calls `create_embedding_model` and `embed_texts`, never a provider class.
There is no fallback model on purpose: vectors from two models cannot share an index.
"""

import logging
from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.embeddings import Embeddings
from langchain_litellm import LiteLLMEmbeddings

from nexusmind.core.config import Settings
from nexusmind.core.errors import AppError
from nexusmind.llm.tokens import count_tokens

logger = logging.getLogger("nexusmind.llm.embeddings")

# 50 chunks of 600 tokens is far below the OpenAI limit per request.
EMBEDDING_BATCH_SIZE = 50

Purpose = Literal["document", "query"]
# Jina makes different vectors for stored text and for questions.
_JINA_TASKS: dict[Purpose, str] = {"document": "retrieval.passage", "query": "retrieval.query"}


class EmbeddingError(AppError):
    """Embedding failed. The message is safe to show. Trying again can help."""

    status_code = 502
    default_message = "Could not create embeddings. Please retry."


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    token_count: int
    model: str

    @property
    def metadata(self) -> dict[str, Any]:
        """Cost tracking, merged into the source metadata. Not charged to the user quota."""
        return {"embeddingModel": self.model, "embeddingTokens": self.token_count}


def create_embedding_model(settings: Settings, *, purpose: Purpose) -> Embeddings:
    """Build the configured model. Raises `RuntimeError` when the settings do not fit."""
    model = settings.embedding_model
    is_jina = settings.embedding_provider == "jina"
    if is_jina != model.startswith("jina-"):
        raise RuntimeError(
            f"EMBEDDING_MODEL {model} does not belong to "
            f"EMBEDDING_PROVIDER {settings.embedding_provider}"
        )
    key = (settings.jina_api_key if is_jina else settings.openai_api_key).get_secret_value()
    if not key:
        raise RuntimeError(f"{'JINA_API_KEY' if is_jina else 'OPENAI_API_KEY'} is required")
    return LiteLLMEmbeddings(
        model=f"{'jina_ai' if is_jina else 'openai'}/{model}",
        api_key=key,
        dimensions=settings.embedding_dimension,
        request_timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries + 1,  # the library counts the first try too
        model_kwargs={"task": _JINA_TASKS[purpose]} if is_jina else {},
    )


async def embed_texts(model: Embeddings, texts: list[str], settings: Settings) -> EmbeddingResult:
    """Embed in batches. Vectors come back in the order of `texts`.

    Raises `EmbeddingError` when the provider fails or returns vectors that do not
    fit the Pinecone index (`EMBEDDING_DIMENSION`).
    """
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[start : start + EMBEDDING_BATCH_SIZE]
        try:
            result = await model.aembed_documents(batch)
        except Exception as exc:
            # Only the type: provider messages can hold part of a key or of the text.
            logger.warning("Embedding request failed: %s", type(exc).__name__)
            raise EmbeddingError() from exc
        if len(result) != len(batch) or any(
            len(vector) != settings.embedding_dimension for vector in result
        ):
            logger.error("Embedding response does not match the request or EMBEDDING_DIMENSION")
            raise EmbeddingError()
        vectors.extend(result)

    tokens = sum(count_tokens(text) for text in texts)
    logger.info("Embedded %d texts, %d tokens, %s", len(texts), tokens, settings.embedding_model)
    return EmbeddingResult(vectors=vectors, token_count=tokens, model=settings.embedding_model)
