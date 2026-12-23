"""Shared building blocks for request and response models."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic.alias_generators import to_camel


def to_js_iso(value: datetime) -> str:
    """Format like JS `Date.toISOString()`: milliseconds and `Z`. Naive values are UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class InputModel(BaseModel):
    """camelCase in JSON. Unknown keys are ignored, as zod does."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    @field_validator("*", mode="before")
    @classmethod
    def _no_null(cls, value: Any) -> Any:
        # zod `.optional()` accepts a missing key but not null. Missing keys skip this check.
        if value is None:
            raise ValueError("Expected a value, received null")
        return value


def field_errors_of(exc: ValidationError) -> dict[str, list[str]]:
    """Group a model's validation errors by top-level field, like zod `fieldErrors`."""
    grouped: dict[str, list[str]] = {}
    for err in exc.errors():
        if err["loc"] and isinstance(err["loc"][0], str):
            grouped.setdefault(err["loc"][0], []).append(err["msg"])
    return grouped
