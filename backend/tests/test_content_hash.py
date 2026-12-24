"""Content hash (task 4.4): skip a source that is already indexed and did not change."""

import pytest

from nexusmind.core.config import TestSettings
from nexusmind.ingestion.content_hash import HASH_KEY, content_hash, is_unchanged
from nexusmind.ingestion.extract import ExtractedContent

SETTINGS = TestSettings(embedding_model="text-embedding-3-small", embedding_dimension=1536)
BASE = ExtractedContent(text="hello world")


def test_same_content_gives_the_same_hash() -> None:
    again = ExtractedContent(text="hello world", title="Other title", metadata={"a": 1})
    assert content_hash(BASE, SETTINGS) == content_hash(again, SETTINGS)


@pytest.mark.parametrize(
    "other",
    [
        ExtractedContent(text="hello world!"),
        ExtractedContent(text="hello world", pages=["hello world"]),
        ExtractedContent(text="hello world", pages=["hello", "world"]),
    ],
)
def test_other_text_or_pages_change_the_hash(other: ExtractedContent) -> None:
    assert content_hash(BASE, SETTINGS) != content_hash(other, SETTINGS)


@pytest.mark.parametrize(
    "change",
    [
        {"embedding_model": "text-embedding-3-large"},
        {"embedding_dimension": 1024},
        {"pinecone_index": "another-index"},
    ],
)
def test_other_index_settings_change_the_hash(change: dict[str, object]) -> None:
    other = SETTINGS.model_copy(update=change)
    assert content_hash(BASE, SETTINGS) != content_hash(BASE, other)


def test_is_unchanged() -> None:
    value = content_hash(BASE, SETTINGS)
    assert is_unchanged({HASH_KEY: value}, value)
    assert not is_unchanged({HASH_KEY: "old"}, value)
    assert not is_unchanged({}, value)
    assert not is_unchanged(None, value)
