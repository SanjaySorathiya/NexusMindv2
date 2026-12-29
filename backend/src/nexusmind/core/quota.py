"""Lifetime token quota per user (same rule as the old `lib/quota.ts`)."""

import logging

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.core.errors import QuotaExceededError
from nexusmind.db.models import User

logger = logging.getLogger("nexusmind.quota")


def ensure_quota(user: User, limit: int) -> None:
    """Raise 402 when the user has used the whole budget. Call before any AI work."""
    if user.token_usage >= limit:
        raise QuotaExceededError(usage=user.token_usage, limit=limit)


async def record_usage(db: AsyncSession, user_id: str, tokens: int) -> None:
    """Add the tokens of one answer. The database adds, so parallel answers all count.

    Best effort: the user already has the answer.
    """
    if tokens <= 0:
        return
    try:
        await db.execute(
            update(User).where(User.id == user_id).values(token_usage=User.token_usage + tokens)
        )
        await db.commit()
    except Exception as exc:
        await db.rollback()
        logger.error("Usage of %d tokens not recorded: %s", tokens, type(exc).__name__)
