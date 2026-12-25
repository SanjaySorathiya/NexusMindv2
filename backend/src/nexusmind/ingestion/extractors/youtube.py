"""YouTube transcripts with `youtube-transcript-api`.

Language rule (decision 2026-12-22): English first, else any transcript, manual before
auto-generated. Long transcripts are cut at 60,000 characters (same as the old server).
"""

import logging
from dataclasses import dataclass

from youtube_transcript_api import (
    AgeRestricted,
    CouldNotRetrieveTranscript,
    IpBlocked,
    NoTranscriptFound,
    RequestBlocked,
    Transcript,
    TranscriptsDisabled,
    VideoUnavailable,
    YouTubeRequestFailed,
    YouTubeTranscriptApi,
)

from nexusmind.ingestion.extractors.errors import ExtractionError, TemporaryExtractionError
from nexusmind.ingestion.extractors.pdf import clean_text

logger = logging.getLogger("nexusmind.ingestion.youtube")

MAX_TRANSCRIPT_CHARS = 60_000
PREFERRED_LANGUAGES = ("en",)


@dataclass(frozen=True)
class YoutubeTranscript:
    text: str
    language_code: str
    is_generated: bool
    original_length: int

    @property
    def truncated(self) -> bool:
        return self.original_length > len(self.text)


def _pick(api: YouTubeTranscriptApi, video_id: str) -> Transcript:
    transcripts = api.list(video_id)
    try:
        return transcripts.find_transcript(PREFERRED_LANGUAGES)
    except NoTranscriptFound:
        # Iteration order: manually created first, then auto-generated.
        first = next(iter(transcripts), None)
        if first is None:
            raise
        return first


def fetch_transcript(video_id: str, api: YouTubeTranscriptApi | None = None) -> YoutubeTranscript:
    """Fetch and join the transcript. Blocking (uses `requests`): call it in a thread.

    Raises `ExtractionError` with a user-safe message on any failure.
    """
    api = api or YouTubeTranscriptApi()
    try:
        transcript = _pick(api, video_id)
        fetched = transcript.fetch()
    except TranscriptsDisabled as exc:
        raise ExtractionError("Transcript is disabled from youtube for this video") from exc
    except NoTranscriptFound as exc:
        raise ExtractionError("No transcript found for this video") from exc
    except VideoUnavailable as exc:
        raise ExtractionError("This YouTube video is unavailable") from exc
    except AgeRestricted as exc:
        raise ExtractionError("Age-restricted videos are not supported") from exc
    except (RequestBlocked, IpBlocked) as exc:
        logger.warning("YouTube blocked the transcript request for %s", video_id)
        raise TemporaryExtractionError("YouTube refused the request. Please retry later.") from exc
    except CouldNotRetrieveTranscript as exc:
        logger.warning("YouTube transcript failed for %s: %s", video_id, exc)
        error = (
            TemporaryExtractionError if isinstance(exc, YouTubeRequestFailed) else ExtractionError
        )
        raise error("Could not fetch transcript. The video may not have captions.") from exc
    except Exception as exc:  # network errors from `requests`
        logger.warning("YouTube transcript request failed for %s: %s", video_id, exc)
        raise TemporaryExtractionError(
            "Could not fetch transcript. The video may not have captions."
        ) from exc

    full = clean_text(" ".join(snippet.text.strip() for snippet in fetched)).strip()
    full = " ".join(full.split())  # captions contain line breaks inside sentences
    if not full:
        raise ExtractionError("No transcript found for this video")
    if len(full) > MAX_TRANSCRIPT_CHARS:
        logger.info(
            "YouTube transcript for %s cut from %d to %d chars",
            video_id,
            len(full),
            MAX_TRANSCRIPT_CHARS,
        )
    return YoutubeTranscript(
        text=full[:MAX_TRANSCRIPT_CHARS],
        language_code=transcript.language_code,
        is_generated=transcript.is_generated,
        original_length=len(full),
    )
