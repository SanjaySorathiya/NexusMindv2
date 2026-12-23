"""Extractors for Text, Markdown, Website (Firecrawl) and YouTube, and the dispatcher.

No network: Firecrawl and YouTube are replaced with small fakes.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from youtube_transcript_api import (
    AgeRestricted,
    FetchedTranscriptSnippet,
    IpBlocked,
    NoTranscriptFound,
    RequestBlocked,
    TranscriptsDisabled,
    VideoUnavailable,
    YouTubeTranscriptApi,
)

from nexusmind.core.config import TestSettings
from nexusmind.db.models import Source, SourceType
from nexusmind.ingestion.extract import extract_source
from nexusmind.ingestion.extractors import (
    ExtractionError,
    YoutubeTranscript,
    extract_text,
    fetch_transcript,
    make_scraper,
    scrape_website,
)
from nexusmind.ingestion.extractors import youtube as youtube_module

# ---------- Text and Markdown ----------


def test_text_is_cleaned_and_stripped() -> None:
    assert extract_text("  hello\x00 world \n") == "hello world"


@pytest.mark.parametrize("content", [None, "", "   \n", "\x00"])
def test_empty_text_is_refused(content: str | None) -> None:
    with pytest.raises(ExtractionError) as info:
        extract_text(content)
    assert info.value.message == "This source has no content"


# ---------- Website (Firecrawl) ----------


@dataclass
class FakeMetadata:
    title: str | None = None
    source_url: str | None = None


@dataclass
class FakeDoc:
    markdown: str | None
    metadata: FakeMetadata | None = None


@dataclass
class FakeScraper:
    doc: FakeDoc | None = None
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def scrape(self, url: str, **options: Any) -> Any:
        self.calls.append((url, options))
        if self.error:
            raise self.error
        return self.doc


async def test_website_returns_markdown_title_and_url() -> None:
    scraper = FakeScraper(
        FakeDoc("# Hello\n\nBody", FakeMetadata(" Hello page ", "https://ex.com/"))
    )
    page = await scrape_website(scraper, "https://ex.com")
    assert page.markdown == "# Hello\n\nBody"
    assert page.title == "Hello page"
    assert page.source_url == "https://ex.com/"
    url, options = scraper.calls[0]
    assert url == "https://ex.com"
    assert options["formats"] == ["markdown"]
    assert options["only_main_content"] is True


async def test_website_without_metadata_uses_request_url() -> None:
    page = await scrape_website(FakeScraper(FakeDoc("text")), "https://ex.com")
    assert page.title is None
    assert page.source_url == "https://ex.com"


@pytest.mark.parametrize("markdown", [None, "", "  \n "])
async def test_website_without_markdown_fails(markdown: str | None) -> None:
    with pytest.raises(ExtractionError) as info:
        await scrape_website(FakeScraper(FakeDoc(markdown)), "https://ex.com")
    assert info.value.message == "Could not extract content from this URL"


async def test_website_sdk_error_gives_safe_message() -> None:
    scraper = FakeScraper(error=RuntimeError("402 Payment Required: secret detail"))
    with pytest.raises(ExtractionError) as info:
        await scrape_website(scraper, "https://ex.com")
    assert info.value.message == "Could not fetch this website. Please try again later."
    assert "secret" not in info.value.message


def test_scraper_needs_api_key() -> None:
    with pytest.raises(ExtractionError) as info:
        make_scraper("")
    assert info.value.message == "Firecrawl is not configured on the server"


def test_scraper_is_built_with_key() -> None:
    assert hasattr(make_scraper("fc-test"), "scrape")


# ---------- YouTube ----------


@dataclass
class FakeTranscript:
    language_code: str
    is_generated: bool
    texts: list[str]

    def fetch(self) -> list[FetchedTranscriptSnippet]:
        return [FetchedTranscriptSnippet(text=t, start=0.0, duration=1.0) for t in self.texts]


@dataclass
class FakeTranscriptList:
    video_id: str
    transcripts: list[FakeTranscript]

    def find_transcript(self, languages: Any) -> FakeTranscript:
        for t in self.transcripts:
            if t.language_code in languages:
                return t
        raise NoTranscriptFound(self.video_id, list(languages), self)  # type: ignore[arg-type]

    def __iter__(self) -> Iterator[FakeTranscript]:
        return iter(self.transcripts)

    def __str__(self) -> str:
        return "fake list"


class FakeYoutubeApi:
    def __init__(
        self, transcripts: list[FakeTranscript] | None = None, error: Exception | None = None
    ) -> None:
        self.transcripts = transcripts or []
        self.error = error

    def list(self, video_id: str) -> FakeTranscriptList:
        if self.error:
            raise self.error
        return FakeTranscriptList(video_id, self.transcripts)


def _fetch(api: FakeYoutubeApi, video_id: str = "abcdefghijk") -> YoutubeTranscript:
    return fetch_transcript(video_id, api=api)  # type: ignore[arg-type]


def test_youtube_prefers_english() -> None:
    api = FakeYoutubeApi(
        [
            FakeTranscript("hi", False, ["namaste"]),
            FakeTranscript("en", True, ["hello", "world"]),
        ]
    )
    result = _fetch(api)
    assert result.text == "hello world"
    assert result.language_code == "en"
    assert result.is_generated is True
    assert result.truncated is False


def test_youtube_falls_back_to_first_available() -> None:
    api = FakeYoutubeApi([FakeTranscript("gu", False, ["kem cho"])])
    result = _fetch(api)
    assert result.text == "kem cho"
    assert result.language_code == "gu"


def test_youtube_whitespace_and_nul_are_cleaned() -> None:
    api = FakeYoutubeApi([FakeTranscript("en", False, [" line one\nline\x00 two ", "three"])])
    assert _fetch(api).text == "line one line two three"


def test_youtube_long_transcript_is_cut() -> None:
    long_text = "a" * (youtube_module.MAX_TRANSCRIPT_CHARS + 500)
    result = _fetch(FakeYoutubeApi([FakeTranscript("en", False, [long_text])]))
    assert len(result.text) == youtube_module.MAX_TRANSCRIPT_CHARS
    assert result.original_length == youtube_module.MAX_TRANSCRIPT_CHARS + 500
    assert result.truncated is True


def test_youtube_empty_list_has_no_transcript() -> None:
    with pytest.raises(ExtractionError) as info:
        _fetch(FakeYoutubeApi([]))
    assert info.value.message == "No transcript found for this video"


def test_youtube_blank_transcript_has_no_transcript() -> None:
    with pytest.raises(ExtractionError) as info:
        _fetch(FakeYoutubeApi([FakeTranscript("en", False, ["  ", ""])]))
    assert info.value.message == "No transcript found for this video"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TranscriptsDisabled("abcdefghijk"), "Transcript is disabled from youtube for this video"),
        (VideoUnavailable("abcdefghijk"), "This YouTube video is unavailable"),
        (AgeRestricted("abcdefghijk"), "Age-restricted videos are not supported"),
        (RequestBlocked("abcdefghijk"), "YouTube refused the request. Please retry later."),
        (IpBlocked("abcdefghijk"), "YouTube refused the request. Please retry later."),
        (ConnectionError("dns"), "Could not fetch transcript. The video may not have captions."),
    ],
)
def test_youtube_errors_map_to_safe_messages(error: Exception, message: str) -> None:
    with pytest.raises(ExtractionError) as info:
        _fetch(FakeYoutubeApi(error=error))
    assert info.value.message == message


def test_youtube_real_client_type_is_accepted() -> None:
    # The default client is the real library class (no request is sent here).
    assert hasattr(YouTubeTranscriptApi(), "list")


# ---------- Dispatcher ----------


def _source(type_: SourceType, **kwargs: Any) -> Source:
    return Source(workspace_id="w1", type=type_, title="t", **kwargs)


SETTINGS = TestSettings(firecrawl_api_key="fc-test")


@pytest.mark.parametrize("type_", [SourceType.TEXT, SourceType.MARKDOWN])
async def test_dispatch_text_and_markdown(type_: SourceType) -> None:
    result = await extract_source(_source(type_, content=" # Title\n\nBody "), SETTINGS)
    assert result.text == "# Title\n\nBody"
    assert result.pages is None
    assert result.title is None


async def test_dispatch_pdf_uses_stored_pages() -> None:
    source = _source(SourceType.PDF, content="ignored", meta={"pages": ["one", "", "three"]})
    result = await extract_source(source, SETTINGS)
    assert result.pages == ["one", "", "three"]
    assert result.text == "one\n\nthree"


async def test_dispatch_pdf_without_pages_uses_content() -> None:
    source = _source(SourceType.PDF, content="stored text", meta={})
    result = await extract_source(source, SETTINGS)
    assert result.text == "stored text"
    assert result.pages is None


async def test_dispatch_website_sets_title_only_when_auto() -> None:
    doc = FakeDoc("Body", FakeMetadata("Page title", "https://ex.com/final"))
    keys: list[str] = []

    def factory(key: str) -> FakeScraper:
        keys.append(key)
        return FakeScraper(doc)

    auto = _source(SourceType.WEBSITE, url="https://ex.com", meta={"autoTitle": True})
    result = await extract_source(auto, SETTINGS, scraper_factory=factory)
    assert keys == ["fc-test"]
    assert result.text == "Body"
    assert result.title == "Page title"
    assert result.metadata == {"sourceUrl": "https://ex.com/final"}

    manual = _source(SourceType.WEBSITE, url="https://ex.com", meta={"autoTitle": False})
    assert (await extract_source(manual, SETTINGS, scraper_factory=factory)).title is None


async def test_dispatch_website_without_key_fails() -> None:
    source = _source(SourceType.WEBSITE, url="https://ex.com", meta={})
    with pytest.raises(ExtractionError) as info:
        await extract_source(source, TestSettings(firecrawl_api_key=""))
    assert info.value.message == "Firecrawl is not configured on the server"


async def test_dispatch_youtube_uses_video_id_from_metadata() -> None:
    seen: list[str] = []

    async def fetcher(video_id: str) -> YoutubeTranscript:
        seen.append(video_id)
        return YoutubeTranscript("words", "en", True, 5)

    source = _source(
        SourceType.YOUTUBE, url="https://youtu.be/zzzzzzzzzzz", meta={"videoId": "abcdefghijk"}
    )
    result = await extract_source(source, SETTINGS, transcript_fetcher=fetcher)
    assert seen == ["abcdefghijk"]
    assert result.text == "words"
    assert result.metadata == {
        "transcriptLanguage": "en",
        "transcriptGenerated": True,
        "transcriptTruncated": False,
    }


async def test_dispatch_youtube_falls_back_to_url() -> None:
    seen: list[str] = []

    async def fetcher(video_id: str) -> YoutubeTranscript:
        seen.append(video_id)
        return YoutubeTranscript("words", "en", False, 5)

    source = _source(SourceType.YOUTUBE, url="https://www.youtube.com/watch?v=abcdefghijk")
    await extract_source(source, SETTINGS, transcript_fetcher=fetcher)
    assert seen == ["abcdefghijk"]


async def test_dispatch_youtube_bad_url_fails() -> None:
    source = _source(SourceType.YOUTUBE, url="https://example.com/video")
    with pytest.raises(ExtractionError) as info:
        await extract_source(source, SETTINGS)
    assert info.value.message == "Enter a valid YouTube URL"


async def test_dispatch_google_drive_is_not_supported() -> None:
    with pytest.raises(ExtractionError):
        await extract_source(_source(SourceType.GOOGLE_DRIVE), SETTINGS)
