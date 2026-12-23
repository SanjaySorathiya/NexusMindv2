"""Workspace request and response models. Rules match the old zod schema."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel

from nexusmind.core.schemas import InputModel as _Input
from nexusmind.core.schemas import to_js_iso

__all__ = ["CHAT_MODELS", "WorkspaceCreate", "WorkspaceOut", "WorkspaceUpdate", "to_js_iso"]

CHAT_MODELS = ("gpt-4o-mini", "gpt-4o")
ChatModel = Literal["gpt-4o-mini", "gpt-4o"]

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Icon = Annotated[str, StringConstraints(strip_whitespace=True, max_length=8)]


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
