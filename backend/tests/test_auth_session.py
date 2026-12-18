"""Session design: signed cookie, hashed token in the `session` table, expiry and revoke."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.auth.sessions import (
    SESSION_COOKIE_NAME,
    create_session,
    find_user_by_cookie,
    revoke_session,
    sign_token,
    verify_cookie,
)
from nexusmind.db.models import AuthSession, User

SECRET = "test-secret-for-sessions"  # noqa: S105


def test_cookie_name_matches_better_auth() -> None:
    assert SESSION_COOKIE_NAME == "better-auth.session_token"


def test_signed_cookie_round_trips() -> None:
    cookie = sign_token("abc123", SECRET)
    assert verify_cookie(cookie, SECRET) == "abc123"


def test_tampered_cookie_is_rejected() -> None:
    cookie = sign_token("abc123", SECRET)
    tampered = "zzz999" + cookie[len("abc123") :]
    assert verify_cookie(tampered, SECRET) is None


def test_cookie_signed_with_another_secret_is_rejected() -> None:
    cookie = sign_token("abc123", "another-secret")
    assert verify_cookie(cookie, SECRET) is None


def test_missing_or_malformed_cookie_is_rejected() -> None:
    assert verify_cookie(None, SECRET) is None
    assert verify_cookie("", SECRET) is None
    assert verify_cookie("no-signature-here", SECRET) is None


async def _make_user(db: AsyncSession) -> User:
    user = User(name="Ada", email="ada@example.com")
    db.add(user)
    await db.commit()
    return user


async def test_session_row_stores_a_hash_not_the_raw_token(db: AsyncSession) -> None:
    user = await _make_user(db)
    cookie = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    await db.commit()

    raw = verify_cookie(cookie, SECRET)
    row = (await db.execute(select(AuthSession))).scalar_one()
    assert raw is not None
    assert row.token != raw
    assert len(row.token) == 64  # SHA-256 hex


async def test_valid_cookie_returns_its_user(db: AsyncSession) -> None:
    user = await _make_user(db)
    cookie = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    await db.commit()

    found = await find_user_by_cookie(db, cookie, SECRET)
    assert found is not None
    assert found.id == user.id


async def test_expired_session_returns_none(db: AsyncSession) -> None:
    user = await _make_user(db)
    cookie = await create_session(db, user.id, ttl_seconds=-1, secret=SECRET)
    await db.commit()

    assert await find_user_by_cookie(db, cookie, SECRET) is None


async def test_tampered_cookie_returns_none_without_a_lookup(db: AsyncSession) -> None:
    user = await _make_user(db)
    cookie = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    await db.commit()

    assert await find_user_by_cookie(db, "bad.signature", SECRET) is None
    assert await find_user_by_cookie(db, cookie, "wrong-secret") is None


async def test_revoke_removes_the_session(db: AsyncSession) -> None:
    user = await _make_user(db)
    cookie = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    await db.commit()

    await revoke_session(db, cookie, SECRET)
    await db.commit()

    assert await find_user_by_cookie(db, cookie, SECRET) is None


async def test_each_sign_in_gets_a_new_token(db: AsyncSession) -> None:
    user = await _make_user(db)
    first = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    second = await create_session(db, user.id, ttl_seconds=3600, secret=SECRET)
    await db.commit()

    assert first != second
