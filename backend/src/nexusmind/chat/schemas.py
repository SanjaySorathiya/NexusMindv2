"""The chat request, as the AI SDK `useChat` hook sends it."""

from typing import Annotated, Any

from pydantic import Field, StringConstraints

from nexusmind.core.chat_models import ChatModel
from nexusmind.core.errors import BadRequestError
from nexusmind.core.schemas import InputModel

MAX_MESSAGE_CHARS = 32_000  # about 8,000 tokens
REGENERATE = "regenerate-message"


class SendMessage(InputModel):
    """Only the last user message is used. The history comes from our own database."""

    conversation_id: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None
    ) = None
    messages: Annotated[list[dict[str, Any]], Field(min_length=1)]
    model: ChatModel | None = None
    web_search: bool = False  # used from 5.6
    trigger: str = "submit-message"


def last_user_text(messages: list[dict[str, Any]]) -> str:
    """The text of the last user message that has any. Raises a 400 if there is none."""
    for message in reversed(messages):
        parts = message.get("parts")
        if message.get("role") != "user" or not isinstance(parts, list):
            continue
        text = "".join(
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
        text = text.replace("\x00", "").strip()  # Postgres cannot store NUL
        if len(text) > MAX_MESSAGE_CHARS:
            raise BadRequestError(
                f"Your message is too long. The limit is {MAX_MESSAGE_CHARS:,} characters."
            )
        if text:
            return text
    raise BadRequestError("A user message is required")


def conversation_title(text: str) -> str:
    """Same rule as the old app."""
    title = " ".join(text.split())
    return f"{title[:72].strip()}…" if len(title) > 72 else title
