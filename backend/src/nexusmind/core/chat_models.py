"""The models a user can pick for a workspace. The client has the same list."""

from typing import Literal

ChatModel = Literal["gpt-4o-mini", "gpt-4o"]
CHAT_MODELS: tuple[ChatModel, ...] = ("gpt-4o-mini", "gpt-4o")
