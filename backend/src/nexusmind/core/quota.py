"""Lifetime token quota per user (same rule as the old `lib/quota.ts`)."""

from nexusmind.core.errors import QuotaExceededError
from nexusmind.db.models import User


def ensure_quota(user: User, limit: int) -> None:
    """Raise 402 when the user has used the whole budget. Call before any AI work."""
    if user.token_usage >= limit:
        raise QuotaExceededError(usage=user.token_usage, limit=limit)
