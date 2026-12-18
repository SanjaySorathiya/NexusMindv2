"""Better Auth compatible endpoints. The client (`useSession`) reads these shapes.

Contract (from `tests/fixtures/contract/auth.json`, and Better Auth's `get-session`):
- 200 with `{ session, user }` when signed in, 200 with `null` when not.
- Timestamps are ISO strings in UTC with milliseconds (`...000Z`).
- `cache-control: no-store`.
"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import ADA, auth_client
from auth_helpers import run_db as _run_db
from auth_helpers import sign_in as _sign_in
from nexusmind.auth.sessions import SESSION_COOKIE_NAME
from nexusmind.db.models import AuthSession

ISO_MS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


@pytest.fixture
def client() -> Iterator[TestClient]:
    with auth_client(ADA) as c:
        yield c


def test_get_session_without_cookie_returns_null(client: TestClient) -> None:
    r = client.get("/api/auth/get-session")
    assert r.status_code == 200
    assert r.json() is None


def test_get_session_is_not_cached(client: TestClient) -> None:
    r = client.get("/api/auth/get-session")
    assert r.headers["cache-control"] == "no-store"


def test_get_session_after_sign_in_returns_session_and_user(client: TestClient) -> None:
    _sign_in(client)
    r = client.get("/api/auth/get-session")
    assert r.status_code == 200
    body = r.json()

    assert set(body) == {"session", "user"}
    assert set(body["session"]) == {
        "expiresAt",
        "token",
        "createdAt",
        "updatedAt",
        "ipAddress",
        "userAgent",
        "userId",
        "id",
    }
    assert set(body["user"]) == {
        "name",
        "email",
        "emailVerified",
        "image",
        "createdAt",
        "updatedAt",
        "id",
    }
    assert body["user"]["email"] == "ada@example.com"
    assert body["user"]["emailVerified"] is True
    assert body["session"]["userId"] == body["user"]["id"]


def test_session_token_is_the_raw_cookie_token(client: TestClient) -> None:
    _sign_in(client)
    cookie = client.cookies.get(SESSION_COOKIE_NAME)
    assert cookie is not None
    raw_token = cookie.rpartition(".")[0]

    body = client.get("/api/auth/get-session").json()
    assert body["session"]["token"] == raw_token


def test_timestamps_use_millisecond_iso_utc(client: TestClient) -> None:
    _sign_in(client)
    body = client.get("/api/auth/get-session").json()
    for value in (
        body["session"]["expiresAt"],
        body["session"]["createdAt"],
        body["session"]["updatedAt"],
        body["user"]["createdAt"],
        body["user"]["updatedAt"],
    ):
        assert ISO_MS_Z.match(value), value


def test_tampered_cookie_returns_null(client: TestClient) -> None:
    _sign_in(client)
    client.cookies.clear()  # send only the forged cookie, not the real one from the jar
    r = client.get(
        "/api/auth/get-session",
        headers={"cookie": f"{SESSION_COOKIE_NAME}=forged-token.deadbeef"},
    )
    assert r.json() is None


def test_expired_session_returns_null(client: TestClient) -> None:
    _sign_in(client)

    async def expire(db: AsyncSession) -> None:
        past = datetime.now(UTC) - timedelta(minutes=1)
        await db.execute(update(AuthSession).values(expires_at=past))

    _run_db(client, expire)
    assert client.get("/api/auth/get-session").json() is None


def test_signed_out_session_returns_null(client: TestClient) -> None:
    _sign_in(client)
    assert client.get("/api/auth/get-session").json() is not None

    client.post("/api/auth/sign-out", json={})
    assert client.get("/api/auth/get-session").json() is None
