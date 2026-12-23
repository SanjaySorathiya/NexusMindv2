"""Embedding client (task 4.3): provider choice, batches, order, size check, token count.

No network: a small fake replaces the LangChain model, or the LiteLLM call below it.
"""

import logging
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from langchain_core.embeddings import Embeddings

from nexusmind.core.config import TestSettings
from nexusmind.llm.embeddings import (
    EMBEDDING_BATCH_SIZE,
    EmbeddingError,
    create_embedding_model,
    embed_texts,
)
from nexusmind.llm.tokens import count_tokens


def _settings(**overrides: Any) -> TestSettings:
    values: dict[str, Any] = {
        "openai_api_key": "sk-test",
        "jina_api_key": "",
        "embedding_provider": "openai",
        "embedding_model": "text-embedding-3-small",
        "embedding_dimension": 3,
    }
    return TestSettings(**(values | overrides))


JINA: dict[str, Any] = {
    "embedding_provider": "jina",
    "embedding_model": "jina-embeddings-v3",
    "jina_api_key": "jina-test",
}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record what reaches LiteLLM and answer with 3-number vectors."""
    calls: list[dict[str, Any]] = []

    async def fake(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(data=[{"embedding": [0.0, 0.0, 1.0]} for _ in kwargs["input"]])

    monkeypatch.setattr(litellm, "aembedding", fake)
    return calls


async def test_openai_is_called_with_model_key_and_dimension(sent: list[dict[str, Any]]) -> None:
    model = create_embedding_model(_settings(), purpose="document")
    assert await model.aembed_documents(["hi"]) == [[0.0, 0.0, 1.0]]
    assert sent[0]["model"] == "openai/text-embedding-3-small"
    assert sent[0]["api_key"] == "sk-test"
    assert sent[0]["dimensions"] == 3
    assert "task" not in sent[0]


@pytest.mark.parametrize(
    ("purpose", "task"), [("document", "retrieval.passage"), ("query", "retrieval.query")]
)
async def test_jina_is_called_with_the_task(
    sent: list[dict[str, Any]], purpose: Any, task: str
) -> None:
    await create_embedding_model(_settings(**JINA), purpose=purpose).aembed_documents(["hi"])
    assert sent[0]["model"] == "jina_ai/jina-embeddings-v3"
    assert sent[0]["api_key"] == "jina-test"
    assert sent[0]["task"] == task


@pytest.mark.parametrize(
    ("overrides", "name"),
    [({"openai_api_key": ""}, "OPENAI_API_KEY"), (JINA | {"jina_api_key": ""}, "JINA_API_KEY")],
)
def test_missing_key_is_refused(overrides: dict[str, Any], name: str) -> None:
    with pytest.raises(RuntimeError, match=name):
        create_embedding_model(_settings(**overrides), purpose="document")


@pytest.mark.parametrize(
    "overrides",
    [
        {"embedding_model": "jina-embeddings-v3"},
        JINA | {"embedding_model": "text-embedding-3-small"},
    ],
)
def test_model_of_the_other_provider_is_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(RuntimeError, match="EMBEDDING_MODEL"):
        create_embedding_model(_settings(**overrides), purpose="document")


class FakeModel(Embeddings):
    """Vector = [number in the text, 0, 0], so order can be checked."""

    def __init__(self, size: int = 3, drop: int = 0, error: Exception | None = None) -> None:
        self.size, self.drop, self.error = size, drop, error
        self.batches: list[int] = []

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self.batches.append(len(texts))
        if self.error:
            raise self.error
        vectors = [[float(t.split()[-1])] + [0.0] * (self.size - 1) for t in texts]
        return vectors[: len(vectors) - self.drop]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        raise NotImplementedError


async def test_texts_are_batched_in_order_and_tokens_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    texts = [f"text {i}" for i in range(EMBEDDING_BATCH_SIZE * 2 + 5)]
    model = FakeModel()
    with caplog.at_level(logging.INFO, logger="nexusmind.llm.embeddings"):
        result = await embed_texts(model, texts, _settings())
    assert model.batches == [EMBEDDING_BATCH_SIZE, EMBEDDING_BATCH_SIZE, 5]
    assert [v[0] for v in result.vectors] == [float(i) for i in range(len(texts))]
    assert result.token_count == sum(count_tokens(t) for t in texts)
    assert result.metadata == {
        "embeddingModel": "text-embedding-3-small",
        "embeddingTokens": result.token_count,
    }
    assert str(result.token_count) in caplog.text
    assert "text 7" not in caplog.text  # user text never reaches the logs


async def test_no_texts_means_no_call() -> None:
    model = FakeModel()
    result = await embed_texts(model, [], _settings())
    assert (result.vectors, result.token_count, model.batches) == ([], 0, [])


async def test_wrong_vector_size_is_refused() -> None:
    with pytest.raises(EmbeddingError):
        await embed_texts(FakeModel(size=4), ["text 1"], _settings())


async def test_missing_vectors_are_refused() -> None:
    with pytest.raises(EmbeddingError):
        await embed_texts(FakeModel(drop=1), ["text 1", "text 2"], _settings())


async def test_provider_error_gives_safe_message() -> None:
    with pytest.raises(EmbeddingError) as info:
        await embed_texts(FakeModel(error=RuntimeError("sk-secret")), ["text 1"], _settings())
    assert info.value.message == "Could not create embeddings. Please retry."
