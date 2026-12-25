"""Which extraction errors are worth another try. No network."""

from typing import Any

import pytest
from firecrawl.v2.utils.error_handler import (
    DNSResolutionError,
    PaymentRequiredError,
    RateLimitError,
    WebsiteNotSupportedError,
)
from youtube_transcript_api import (
    AgeRestricted,
    IpBlocked,
    NoTranscriptFound,
    TranscriptsDisabled,
    VideoUnavailable,
    VideoUnplayable,
    YouTubeRequestFailed,
)

from nexusmind.ingestion.extractors.errors import ExtractionError, TemporaryExtractionError
from nexusmind.ingestion.extractors.website import scrape_website
from nexusmind.ingestion.extractors.youtube import fetch_transcript

VIDEO = "abcdefghijk"


class FailingScraper:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def scrape(self, url: str, **_: Any) -> Any:
        raise self.error


class FailingYoutube:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def list(self, video_id: str) -> Any:
        raise self.error


async def _website_error(error: Exception) -> ExtractionError:
    with pytest.raises(ExtractionError) as info:
        await scrape_website(FailingScraper(error), "https://ex.com")
    return info.value


def _youtube_error(error: Exception) -> ExtractionError:
    with pytest.raises(ExtractionError) as info:
        fetch_transcript(VIDEO, FailingYoutube(error))  # type: ignore[arg-type]
    return info.value


@pytest.mark.parametrize("error", [RateLimitError("429"), ConnectionError("dns"), TimeoutError()])
async def test_website_temporary_errors(error: Exception) -> None:
    assert isinstance(await _website_error(error), TemporaryExtractionError)


@pytest.mark.parametrize(
    "error", [PaymentRequiredError("402"), WebsiteNotSupportedError("403"), DNSResolutionError("x")]
)
async def test_website_permanent_errors(error: Exception) -> None:
    assert not isinstance(await _website_error(error), TemporaryExtractionError)


@pytest.mark.parametrize(
    "error",
    [
        IpBlocked(VIDEO),
        YouTubeRequestFailed(VIDEO, RuntimeError("500")),  # type: ignore[arg-type]
        ConnectionError("dns"),
    ],
)
def test_youtube_temporary_errors(error: Exception) -> None:
    assert isinstance(_youtube_error(error), TemporaryExtractionError)


@pytest.mark.parametrize(
    "error",
    [
        TranscriptsDisabled(VIDEO),
        VideoUnavailable(VIDEO),
        AgeRestricted(VIDEO),
        NoTranscriptFound(VIDEO, ["en"], None),  # type: ignore[arg-type]
        VideoUnplayable(VIDEO, "private", []),
    ],
)
def test_youtube_permanent_errors(error: Exception) -> None:
    assert not isinstance(_youtube_error(error), TemporaryExtractionError)
