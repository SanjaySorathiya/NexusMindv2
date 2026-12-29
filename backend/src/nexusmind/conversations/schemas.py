"""Conversation request and response models. Shapes match the old Express server."""

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints, field_serializer
from pydantic.alias_generators import to_camel

from nexusmind.core.schemas import InputModel, to_js_iso
from nexusmind.db.models import MessageRole

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ConversationCreate(InputModel):
    title: Title | None = None


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)


class ConversationOut(_Out):
    id: str
    workspace_id: str
    title: str | None
    summary: str | None
    summary_message_count: int
    summarized_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @field_serializer("summarized_at", "created_at", "updated_at")
    def _dates(self, value: datetime | None) -> str | None:
        return to_js_iso(value) if value else None


class MessageOut(_Out):
    id: str
    conversation_id: str
    role: MessageRole
    content: str
    citations: list[dict[str, Any]] | None
    created_at: datetime

    @field_serializer("created_at")
    def _dates(self, value: datetime) -> str:
        return to_js_iso(value)


class Citation(BaseModel):
    """One source behind an answer. Workspace sources have `source_id`, web results have `url`."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    source_id: str | None = None
    source_title: str
    source_type: str  # a SourceType value, or "WEB"
    chunk_id: str | None = None
    chunk_index: int | None = None
    page: int | None = None
    url: str | None = None
    excerpt: str
    score: float | None = None

    def to_json(self) -> dict[str, Any]:
        """The stored and streamed shape. Empty fields are left out, as the client expects."""
        return self.model_dump(by_alias=True, exclude_none=True)
