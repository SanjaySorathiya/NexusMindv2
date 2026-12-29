"""Token quota: the 402 dependency and usage recording."""

import asyncio
import logging

import pytest
from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from auth_helpers import ADA, auth_client, run_db, sign_in
from nexusmind.auth.deps import UserWithQuota
from nexusmind.core.quota import record_usage
from nexusmind.db.models import User

router = APIRouter()


@router.post("/_ai")
async def _ai(user: UserWithQuota) -> dict[str, int]:
    return {"usage": user.token_usage}


def test_the_dependency_refuses_a_used_up_budget() -> None:
    with auth_client(ADA, (router,)) as client:
        assert client.post("/_ai").status_code == 401
        sign_in(client)
        assert client.post("/_ai").json() == {"usage": 0}
        user_id = client.get("/api/auth/get-session").json()["user"]["id"]
        limit = client.get("/api/user/quota").json()["limit"]
        run_db(client, lambda db: record_usage(db, user_id, limit - 1))
        assert client.post("/_ai").status_code == 200
        run_db(client, lambda db: record_usage(db, user_id, 1))
        r = client.post("/_ai")
        assert r.status_code == 402
        details = {"usage": limit, "limit": limit}
        assert r.json() == {"error": "Token quota exceeded", "details": details}
        assert client.get("/api/user/quota").json()["isExhausted"] is True


async def _user(sessions: async_sessionmaker[AsyncSession]) -> str:
    async with sessions() as db:
        user = User(name="Ada", email="ada@example.com", email_verified=True)
        db.add(user)
        await db.commit()
        return user.id


async def test_stale_sessions_do_not_lose_usage(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    user_id = await _user(session_factory)
    async with session_factory() as first, session_factory() as second:
        await first.get(User, user_id)
        await second.get(User, user_id)
        await record_usage(first, user_id, 10)
        await record_usage(second, user_id, 5)
        await record_usage(first, user_id, 0)
        await record_usage(first, user_id, -3)
    async with session_factory() as db:
        user = await db.get(User, user_id)
        assert user is not None
        assert user.token_usage == 15


async def test_a_database_error_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        async def execute(self, *_: object) -> None:
            await asyncio.sleep(0)
            raise RuntimeError("private")

        async def rollback(self) -> None:
            return None

    with caplog.at_level(logging.ERROR, logger="nexusmind"):
        await record_usage(Broken(), "u", 7)  # type: ignore[arg-type]
    assert "Usage of 7 tokens not recorded" in caplog.text
    assert "private" not in caplog.text
