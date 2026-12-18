"""Session cookie design.

- The cookie holds `<random token>.<HMAC signature>`, signed with `AUTH_SECRET`.
- The `session` table stores only the SHA-256 hash of the token.
  A database leak does not expose live cookies.
- Each row has an expiry. Sign-in creates a new row. Sign-out deletes it (rotation on sign-in).
"""

import hashlib
import hmac
import secrets
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.db.models import AuthSession, User, utcnow

SESSION_COOKIE_NAME = "better-auth.session_token"


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _signature(token: str, secret: str) -> str:
    return hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def sign_token(token: str, secret: str) -> str:
    """Return the cookie value for a raw token."""
    return f"{token}.{_signature(token, secret)}"


def verify_cookie(cookie: str | None, secret: str) -> str | None:
    """Return the raw token if the signature is valid, otherwise None."""
    if not cookie or "." not in cookie:
        return None
    token, _, signature = cookie.rpartition(".")
    if not token or not hmac.compare_digest(signature, _signature(token, secret)):
        return None
    return token


async def create_session(
    db: AsyncSession,
    user_id: str,
    *,
    ttl_seconds: int,
    secret: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str:
    """Create a session row and return the signed cookie value. The caller commits."""
    token = secrets.token_urlsafe(32)
    db.add(
        AuthSession(
            token=_hash_token(token),
            expires_at=utcnow() + timedelta(seconds=ttl_seconds),
            user_id=user_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    )
    await db.flush()
    return sign_token(token, secret)


async def find_session_by_cookie(
    db: AsyncSession, cookie: str | None, secret: str
) -> tuple[AuthSession, User] | None:
    """Return the session row and its user for a valid, unexpired cookie. Otherwise None."""
    token = verify_cookie(cookie, secret)
    if token is None:
        return None
    result = await db.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(
            AuthSession.token == _hash_token(token),
            AuthSession.expires_at > utcnow(),
        )
    )
    row = result.first()
    if row is None:
        return None
    session_row, user = row
    return session_row, user


async def find_user_by_cookie(db: AsyncSession, cookie: str | None, secret: str) -> User | None:
    """Return the user for a valid, unexpired cookie. Otherwise None."""
    found = await find_session_by_cookie(db, cookie, secret)
    return None if found is None else found[1]


async def revoke_session(db: AsyncSession, cookie: str | None, secret: str) -> None:
    """Delete the session row for a cookie. Bad or unknown cookies do nothing.

    The caller commits.
    """
    token = verify_cookie(cookie, secret)
    if token is None:
        return
    await db.execute(delete(AuthSession).where(AuthSession.token == _hash_token(token)))
