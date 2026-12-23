"""Chunking (task 4.3): token-based chunks with overlap, never across a PDF page."""

import time

import pytest

from nexusmind.ingestion.chunking import (
    CHUNK_OVERLAP_TOKENS,
    CHUNK_SIZE_TOKENS,
    chunk_content,
    chunk_pages,
    chunk_text,
)
from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.llm.tokens import count_tokens


def _words(count: int, prefix: str = "word") -> str:
    return " ".join(f"{prefix}{i}" for i in range(count))


def test_count_tokens_matches_cl100k() -> None:
    assert count_tokens("hello world") == 2
    assert count_tokens("") == 0


def test_count_tokens_accepts_special_token_text() -> None:
    # tiktoken raises on this by default, and a user document can contain it.
    assert count_tokens("before <|endoftext|> after") > 0


def test_short_text_is_one_chunk() -> None:
    chunks = chunk_text("  A short note.  ")
    assert [(c.index, c.content, c.page) for c in chunks] == [(0, "A short note.", None)]
    assert chunks[0].token_count == count_tokens("A short note.")


@pytest.mark.parametrize("text", ["", "  \n\n "])
def test_blank_text_has_no_chunks(text: str) -> None:
    assert chunk_text(text) == []


def test_long_text_respects_the_token_limit_and_keeps_every_word() -> None:
    text = _words(3000)
    chunks = chunk_text(text)
    assert len(chunks) > 1
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert all(c.token_count <= CHUNK_SIZE_TOKENS for c in chunks)
    assert all(c.token_count == count_tokens(c.content) for c in chunks)
    assert set(" ".join(c.content for c in chunks).split()) == set(text.split())


def test_neighbour_chunks_overlap() -> None:
    chunks = chunk_text(_words(3000))
    for left, right in zip(chunks, chunks[1:], strict=False):
        shared = [w for w in left.content.split() if w in set(right.content.split())]
        assert shared
        assert count_tokens(" ".join(shared)) <= CHUNK_OVERLAP_TOKENS


def test_split_happens_at_paragraphs_first() -> None:
    paragraphs = [_words(150, name) for name in ("red", "blue", "green", "black")]
    assert all(count_tokens(p) < CHUNK_SIZE_TOKENS for p in paragraphs)
    chunks = chunk_text("\n\n".join(paragraphs))
    assert len(chunks) > 1
    ends = tuple(p.split()[-1] for p in paragraphs)
    assert all(c.content.endswith(ends) for c in chunks)


def test_sentences_keep_their_full_stop() -> None:
    text = " ".join(f"Sentence number {i} has a few words in it." for i in range(300))
    chunks = chunk_text(text)
    assert len(chunks) > 1
    assert all(c.content.startswith("Sentence") and c.content.endswith(".") for c in chunks)


@pytest.mark.parametrize("text", ["a" * 100_000, "नमस्ते" * 5_000, "🙂" * 5_000])
def test_text_without_spaces_is_split_fast_and_without_loss(text: str) -> None:
    start = time.perf_counter()
    chunks = chunk_text(text)
    assert time.perf_counter() - start < 10
    assert all(c.token_count <= CHUNK_SIZE_TOKENS for c in chunks)
    assert all(c.content in text for c in chunks)  # no broken characters
    assert sum(len(c.content) for c in chunks) >= len(text)


def test_pages_never_mix_and_index_is_global() -> None:
    chunks = chunk_pages(["first page", "  ", _words(1500, "third")])
    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert (chunks[0].content, chunks[0].page) == ("first page", 1)
    assert len(chunks) > 2
    assert all(c.page == 3 and "first" not in c.content for c in chunks[1:])


def test_chunk_content_uses_pages_when_present() -> None:
    with_pages = ExtractedContent(text="one\n\ntwo", pages=["one", "two"])
    assert [(c.content, c.page) for c in chunk_content(with_pages)] == [("one", 1), ("two", 2)]
    assert [c.page for c in chunk_content(ExtractedContent(text="one\n\ntwo"))] == [None]
