"""Workspace request and response models. Rules match the old zod schema."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

CHAT_MODELS = ("gpt-4o-mini", "gpt-4o")
ChatModel = Literal["gpt-4o-mini", "gpt-4o"]

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Icon = Annotated[str, StringConstraints(strip_whitespace=True, max_length=8)]


def to_js_iso(value: datetime) -> str:
    """Format like JS `Date.toISOString()`: milliseconds and `Z`. Naive values are UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Input(BaseModel):
    """camelCase in JSON. Unknown keys are ignored, as zod does."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    @field_validator("*", mode="before")
    @classmethod
    def _no_null(cls, value: Any) -> Any:
        # zod `.optional()` accepts a missing key but not null. Missing keys skip this check.
        if value is None:
            raise ValueError("Expected a value, received null")
        return value


class WorkspaceCreate(_Input):
    title: Title
    description: Description | None = None
    icon: Icon | None = None
    default_model: ChatModel | None = None


class WorkspaceUpdate(_Input):
    title: Title | None = None
    description: Description | None = None
    icon: Icon | None = None
    default_model: ChatModel | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("At least one field is required")
        return self


class WorkspaceOut(BaseModel):
    """Same fields as the old `workspaceSelect`. No `userId`."""

    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: str
    title: str
    description: str | None
    icon: str | None
    default_model: str | None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _dates(self, value: datetime) -> str:
        return to_js_iso(value)
