"""Vector store (task 4.4): documents, replace, delete, errors, and the index setup."""

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pinecone import Pinecone
from pinecone.exceptions import NotFoundException

from nexusmind.core.config import TestSettings
from nexusmind.ingestion.chunking import Chunk
from nexusmind.vectorstore import VectorStore, VectorStoreError
from nexusmind.vectorstore.index import ensure_index
from vector_fakes import FakePinecone

WS = "workspace-1"


def _chunks(*texts: str, page: int | None = None) -> list[Chunk]:
    return [Chunk(index=i, content=t, token_count=1, page=page) for i, t in enumerate(texts)]


@pytest.fixture
def pinecone() -> FakePinecone:
    return FakePinecone()


@pytest.fixture
def store(pinecone: FakePinecone) -> VectorStore:
    return VectorStore(cast(Pinecone, pinecone), "test-index")


async def _add(store: VectorStore, source_id: str, *texts: str, ws: str = WS) -> None:
    await store.replace_source(ws, source_id, _chunks(*texts), [[0.1, 0.2] for _ in texts])


# --- upsert -------------------------------------------------------------------


async def test_document_holds_vector_text_and_metadata(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    await store.replace_source(WS, "s1", _chunks("hello", page=3), [[0.1, 0.2]])
    assert pinecone.fake_index.namespaces[WS] == {
        "s1#0": {
            "_id": "s1#0",
            "embedding": [0.1, 0.2],
            "chunk_text": "hello",
            "workspace_id": WS,
            "source_id": "s1",
            "chunk_index": 0,
            "page": 3,
        }
    }
    assert pinecone.index_names == ["test-index"]


async def test_page_is_left_out_when_the_source_has_no_pages(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    await _add(store, "s1", "hello")
    assert "page" not in pinecone.fake_index.namespaces[WS]["s1#0"]


async def test_reindex_leaves_no_old_chunks(store: VectorStore, pinecone: FakePinecone) -> None:
    await _add(store, "s1", "one", "two", "three")
    await _add(store, "s2", "other")
    await _add(store, "s1", "new")
    rows = pinecone.fake_index.namespaces[WS]
    assert {i: d["chunk_text"] for i, d in rows.items()} == {"s1#0": "new", "s2#0": "other"}


async def test_chunk_and_vector_counts_must_match(store: VectorStore) -> None:
    with pytest.raises(ValueError):
        await store.replace_source(WS, "s1", _chunks("a", "b"), [[0.1, 0.2]])


async def test_partly_refused_upsert_is_an_error(
    store: VectorStore, pinecone: FakePinecone, caplog: pytest.LogCaptureFixture
) -> None:
    pinecone.fake_index.reject_last = 1
    with caplog.at_level(logging.WARNING), pytest.raises(VectorStoreError) as caught:
        await _add(store, "s1", "one", "two")
    assert str(caught.value) == "Could not save to the search index. Please retry."
    assert "secret detail" not in caplog.text


async def test_provider_error_is_wrapped(store: VectorStore, pinecone: FakePinecone) -> None:
    pinecone.fake_index.error = RuntimeError("secret detail")
    with pytest.raises(VectorStoreError) as caught:
        await _add(store, "s1", "one")
    assert "secret" not in str(caught.value)


async def test_missing_index_is_an_error(store: VectorStore, pinecone: FakePinecone) -> None:
    """A wrong PINECONE_INDEX must not look like "nothing to delete"."""
    pinecone.missing_index = True
    with pytest.raises(VectorStoreError):
        await store.delete_sources(WS, ["s1"])


# --- delete -------------------------------------------------------------------


async def test_delete_sources_keeps_other_sources_and_workspaces(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    for source_id in ("s1", "s2", "s3"):
        await _add(store, source_id, "a", "b")
    await _add(store, "s1", "a", ws="workspace-2")
    await store.delete_sources(WS, ["s1", "s2"])
    assert pinecone.fake_index.source_ids(WS) == {"s3"}
    assert pinecone.fake_index.source_ids("workspace-2") == {"s1"}


async def test_delete_from_a_namespace_that_does_not_exist(store: VectorStore) -> None:
    await store.delete_sources(WS, ["s1"])
    await store.delete_workspace(WS)


async def test_delete_workspace_removes_the_namespace(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    await _add(store, "s1", "a")
    await store.delete_workspace(WS)
    assert WS not in pinecone.fake_index.namespaces


# --- index setup --------------------------------------------------------------


class FakeIndexes:
    def __init__(self, fields: dict[str, Any] | None = None) -> None:
        self.fields = fields
        self.created: list[dict[str, Any]] = []

    def describe(self, name: str) -> Any:
        if self.fields is None:
            raise NotFoundException()
        return SimpleNamespace(schema=SimpleNamespace(fields=self.fields))

    def create(self, **kwargs: Any) -> None:
        self.created.append(kwargs)


def _setup(indexes: FakeIndexes, name: str = "test-index", dimension: int = 1536) -> bool:
    settings = TestSettings(pinecone_index=name, embedding_dimension=dimension)
    return ensure_index(cast(Pinecone, SimpleNamespace(indexes=indexes)), settings)


def _fields(dimension: int = 1536, sparse: bool = True) -> dict[str, Any]:
    fields: dict[str, Any] = {"embedding": SimpleNamespace(dimension=dimension, metric="cosine")}
    if sparse:
        fields["chunk_text"] = SimpleNamespace(
            sparse_embed=SimpleNamespace(
                model="pinecone-sparse-english-v0",
                write_parameters={"max_tokens_per_sequence": 2048},
            )
        )
    return fields


def test_index_is_created_with_dense_and_sparse_fields() -> None:
    indexes = FakeIndexes()
    assert _setup(indexes) is True
    (call,) = indexes.created
    assert call["name"] == "test-index"
    fields = call["schema"]["fields"]
    assert (fields["embedding"]["dimension"], fields["embedding"]["metric"]) == (1536, "cosine")
    sparse = fields["chunk_text"]["sparse_embed"]
    assert sparse["model"] == "pinecone-sparse-english-v0"
    # Chunks can hold 600 tokens. The model default of 512 would cut them.
    assert sparse["write_parameters"] == {"max_tokens_per_sequence": 2048}


def test_matching_index_is_left_alone() -> None:
    indexes = FakeIndexes(_fields())
    assert _setup(indexes) is False
    assert indexes.created == []


@pytest.mark.parametrize("fields", [_fields(dimension=1024), _fields(sparse=False), {}])
def test_index_with_other_fields_is_refused(fields: dict[str, Any]) -> None:
    indexes = FakeIndexes(fields)
    with pytest.raises(RuntimeError, match="does not match"):
        _setup(indexes)
    assert indexes.created == []


def test_v1_index_is_never_used() -> None:
    indexes = FakeIndexes()
    with pytest.raises(RuntimeError, match="v1"):
        _setup(indexes, name="nexusmind")
    assert indexes.created == []


# --- search -------------------------------------------------------------------


async def test_search_fuses_the_dense_and_sparse_rankings(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    await _add(store, "s1", "zero", "one", "two")
    matches = await store.search(WS, "a question", [0.3, 0.4], top_k=2)
    assert [(m.source_id, m.chunk_index) for m in matches] == [("s1", 0), ("s1", 1)]
    assert matches[0].score > matches[1].score
    assert pinecone.fake_index.searches == [
        {
            "namespace": WS,
            "top_k": 2,
            "score_by": [
                {"type": "dense_vector", "fields": ["embedding"], "values": [0.3, 0.4]},
                {"type": "sparse_embed", "fields": ["chunk_text"], "query": "a question"},
            ],
            "fusion": {"type": "rrf"},
        }
    ]


async def test_search_in_a_workspace_without_sources_finds_nothing(store: VectorStore) -> None:
    assert await store.search("empty", "a question", [0.3, 0.4], top_k=2) == []


async def test_search_failure_has_its_own_message(
    store: VectorStore, pinecone: FakePinecone
) -> None:
    pinecone.fake_index.error = RuntimeError("secret detail")
    with pytest.raises(VectorStoreError) as error:
        await store.search(WS, "a question", [0.3, 0.4], top_k=2)
    assert error.value.message == "Could not search your sources. Please retry."
