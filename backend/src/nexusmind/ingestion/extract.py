"""Pick the right extractor for a source and return its text.

Used by the `extract` node of the ingestion graph (4.6). Every failure raises
`ExtractionError` with a message that is safe to save as `processingError`.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from nexusmind.core.config import Settings
from nexusmind.db.models import Source, SourceType
from nexusmind.ingestion.extractors.errors import ExtractionError
from nexusmind.ingestion.extractors.pdf import clean_text
from nexusmind.ingestion.extractors.text import extract_text
from nexusmind.ingestion.extractors.website import Scraper, make_scraper, scrape_website
from nexusmind.ingestion.extractors.youtube import YoutubeTranscript, fetch_transcript
from nexusmind.sources.schemas import youtube_video_id

ScraperFactory = Callable[[str], Scraper]
TranscriptFetcher = Callable[[str], Awaitable[YoutubeTranscript]]


async def _fetch_transcript_in_thread(video_id: str) -> YoutubeTranscript:
    return await asyncio.to_thread(fetch_transcript, video_id)


@dataclass(frozen=True)
class ExtractedContent:
    """Text for chunking. `pages` is set for PDFs so chunks never cross a page."""

    text: str
    pages: list[str] | None = None
    title: str | None = None  # a better title, only when the user gave none
    metadata: dict[str, Any] = field(default_factory=dict)  # merged into source metadata


def _pdf(source: Source) -> ExtractedContent:
    meta = source.meta or {}
    raw_pages = meta.get("pages")
    if isinstance(raw_pages, list) and any(isinstance(p, str) and p.strip() for p in raw_pages):
        pages = [clean_text(p).strip() if isinstance(p, str) else "" for p in raw_pages]
        return ExtractedContent(text="\n\n".join(p for p in pages if p), pages=pages)
    # Pages are always stored at upload; the stored content is the fallback.
    return ExtractedContent(text=extract_text(source.content))


async def _website(source: Source, settings: Settings, factory: ScraperFactory) -> ExtractedContent:
    if not source.url:
        raise ExtractionError("This source has no URL")
    scraper = factory(settings.firecrawl_api_key.get_secret_value())
    page = await scrape_website(scraper, source.url)
    auto_title = bool((source.meta or {}).get("autoTitle"))
    return ExtractedContent(
        text=page.markdown,
        title=page.title if auto_title else None,
        metadata={"sourceUrl": page.source_url},
    )


async def _youtube(source: Source, fetcher: TranscriptFetcher) -> ExtractedContent:
    video_id = (source.meta or {}).get("videoId") or youtube_video_id(source.url or "")
    if not isinstance(video_id, str) or not video_id:
        raise ExtractionError("Enter a valid YouTube URL")
    transcript = await fetcher(video_id)
    return ExtractedContent(
        text=transcript.text,
        metadata={
            "transcriptLanguage": transcript.language_code,
            "transcriptGenerated": transcript.is_generated,
            "transcriptTruncated": transcript.truncated,
        },
    )


async def extract_source(
    source: Source,
    settings: Settings,
    *,
    scraper_factory: ScraperFactory = make_scraper,
    transcript_fetcher: TranscriptFetcher = _fetch_transcript_in_thread,
) -> ExtractedContent:
    """Return the text of one source. Raises `ExtractionError` on failure."""
    match source.type:
        case SourceType.TEXT | SourceType.MARKDOWN:
            return ExtractedContent(text=extract_text(source.content))
        case SourceType.PDF:
            return _pdf(source)
        case SourceType.WEBSITE:
            return await _website(source, settings, scraper_factory)
        case SourceType.YOUTUBE:
            return await _youtube(source, transcript_fetcher)
        case _:
            raise ExtractionError("This source type is not supported yet")
