"""Memory request and response models. Shapes match the old Express server."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints
from pydantic.alias_generators import to_camel

from nexusmind.core.schemas import InputModel

MemoryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class MemoryCreate(InputModel):
    memory: MemoryText
    metadata: dict[str, Any] | None = None


class MemoryUpdate(InputModel):
    memory: MemoryText


class MemoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, alias_generator=to_camel, populate_by_name=True)

    id: str
    memory: str
    created_at: str
    updated_at: str
    metadata: dict[str, Any] | None
    categories: list[str]
    source: Literal["manual", "learned"]
