"""Split source text into chunks for embedding (replaces `chunking.ts`).

Size is measured in tokens, not characters. The splitter tries paragraphs first, then
lines, sentences, words, and single characters last. PDF chunks never cross a page.
Overlap is made of whole pieces, so two neighbours share no text when the last
piece (for example a long paragraph) is bigger than the overlap.

CPU-bound: call it in a thread for long sources.
"""

from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from nexusmind.ingestion.extract import ExtractedContent
from nexusmind.llm.tokens import count_tokens

CHUNK_SIZE_TOKENS = 600
CHUNK_OVERLAP_TOKENS = 72  # 12%

_splitter = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE_TOKENS,
    chunk_overlap=CHUNK_OVERLAP_TOKENS,
    length_function=count_tokens,
    separators=["\n\n", "\n", ". ", " ", ""],
    keep_separator="end",  # the full stop stays with its sentence
)


@dataclass(frozen=True)
class Chunk:
    index: int  # position in the source, starts at 0
    content: str
    token_count: int
    page: int | None = None  # PDF only, starts at 1


def chunk_pages(pages: list[str]) -> list[Chunk]:
    """Chunk each page on its own. Blank pages are skipped, page numbers are kept."""
    parts = [
        (part, number)
        for number, page in enumerate(pages, start=1)
        for part in _splitter.split_text(page)
    ]
    return [
        Chunk(index=i, content=part, token_count=count_tokens(part), page=number)
        for i, (part, number) in enumerate(parts)
    ]


def chunk_text(text: str) -> list[Chunk]:
    """Chunk text that has no pages. Blank text gives no chunks."""
    return [
        Chunk(index=i, content=part, token_count=count_tokens(part))
        for i, part in enumerate(_splitter.split_text(text))
    ]


def chunk_content(content: ExtractedContent) -> list[Chunk]:
    """Chunk the result of `extract_source`, by page when there are pages."""
    return chunk_pages(content.pages) if content.pages else chunk_text(content.text)
