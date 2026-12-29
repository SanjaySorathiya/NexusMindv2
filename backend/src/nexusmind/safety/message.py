"""Check a chat message before anything is saved or any answer token is spent."""

import asyncio

from nexusmind.core.errors import ContentPolicyError, SafetyUnavailableError
from nexusmind.safety.guard import Guard, GuardError
from nexusmind.safety.moderation import Moderator

INJECTION = "prompt_injection"


async def check_message(text: str, moderator: Moderator, guard: Guard) -> None:
    """Raises a 400 for harmful content or an attack, and a 503 if the guard could not run."""
    categories, attack = await asyncio.gather(
        moderator.flagged_categories(text), guard.message_is_attack(text), return_exceptions=True
    )
    if isinstance(categories, BaseException):
        raise categories
    if attack is True:
        categories = [*categories, INJECTION]
    if categories:
        raise ContentPolicyError(categories)
    if isinstance(attack, GuardError):
        raise SafetyUnavailableError() from attack
    if isinstance(attack, BaseException):
        raise attack
