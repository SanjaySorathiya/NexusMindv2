"""Source request and response models. Rules match the old zod `sourceValidator.ts`."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
)
from pydantic.alias_generators import to_camel

from nexusmind.core.schemas import InputModel as _Input
from nexusmind.core.schemas import to_js_iso

# Old source types only. GOOGLE_DRIVE exists in the database enum but has no route yet (Phase 11).
ListType = Literal["PDF", "WEBSITE", "YOUTUBE", "TEXT", "MARKDOWN"]
ListStatus = Literal["PENDING", "PROCESSING", "READY", "FAILED"]

SourceTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
OptionalTitle = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _web_url(value: str) -> str:
    """An absolute http or https URL with a host. Other schemes are refused (SSRF guard)."""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc or " " in value:
        raise ValueError("Enter a valid URL")
    return value


WebUrl = Annotated[str, StringConstraints(strip_whitespace=True), AfterValidator(_web_url)]

_YOUTUBE_PATTERNS = (
    re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/)([\w-]{11})"),
    re.compile(r"youtube\.com/shorts/([\w-]{11})"),
)


def youtube_video_id(url: str) -> str | None:
    """The 11-character video id, from the same URL patterns as the old server."""
    for pattern in _YOUTUBE_PATTERNS:
        match = pattern.search(url)
        if match:
            return match.group(1)
    return None


class ListQuery(BaseModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True)] | None = None
    type: ListType | None = None
    status: ListStatus | None = None


class TextSourceCreate(_Input):
    type: Literal["TEXT", "MARKDOWN"]
    title: SourceTitle
    content: NonEmpty


class WebsiteImport(_Input):
    url: WebUrl
    title: OptionalTitle | None = None


class YoutubeImport(_Input):
    url: NonEmpty
    title: OptionalTitle | None = None


class BulkDelete(_Input):
    source_ids: Annotated[list[NonEmpty], Field(min_length=1)]


class SourceOut(BaseModel):
    """Same fields as the old `sourceSelect`."""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: str
    workspace_id: str
    type: str
    title: str
    content: str | None
    url: str | None
    status: str
    metadata: dict[str, Any] | None = Field(validation_alias="meta")
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _dates(self, value: datetime) -> str:
        return to_js_iso(value)
