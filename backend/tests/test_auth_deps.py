"""Auth dependencies, workspace ownership, and GET /api/user/quota."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import ADA, BOB, auth_client, run_db, sign_in
from nexusmind.auth.deps import CurrentUser, OwnedWorkspace, require_auth
from nexusmind.db.models import AuthSession, User, Workspace

router = APIRouter(prefix="/_test", dependencies=require_auth)


@router.get("/me")
async def me(user: CurrentUser) -> dict[str, str]:
    return {"id": user.id}


@router.get("/workspaces/{workspace_id}")
async def workspace(ws: OwnedWorkspace) -> dict[str, str]:
    return {"id": ws.id, "title": ws.title}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with auth_client(ADA, routers=(router,)) as c:
        yield c


def _user_id(client: TestClient, email: str) -> str:
    async def find(db: AsyncSession) -> str:
        return (await db.execute(select(User).where(User.email == email))).scalar_one().id

    return str(run_db(client, find))


def _create_workspace(client: TestClient, owner_id: str, title: str) -> str:
    async def create(db: AsyncSession) -> str:
        ws = Workspace(user_id=owner_id, title=title)
        db.add(ws)
        await db.flush()
        return str(ws.id)

    return str(run_db(client, create))


# --- get_current_user / require_auth ----------------------------------------


def test_protected_route_without_cookie_is_401(client: TestClient) -> None:
    r = client.get("/_test/me")
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


def test_protected_route_with_session_returns_the_user(client: TestClient) -> None:
    sign_in(client)
    r = client.get("/_test/me")
    assert r.status_code == 200
    assert r.json()["id"] == _user_id(client, "ada@example.com")


def test_protected_route_with_expired_session_is_401(client: TestClient) -> None:
    sign_in(client)

    async def expire(db: AsyncSession) -> None:
        await db.execute(
            update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )

    run_db(client, expire)
    r = client.get("/_test/me")
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


# --- Workspace ownership ----------------------------------------------------


def test_owner_can_read_their_workspace(client: TestClient) -> None:
    sign_in(client)
    ws_id = _create_workspace(client, _user_id(client, "ada@example.com"), "Ada notes")
    r = client.get(f"/_test/workspaces/{ws_id}")
    assert r.status_code == 200
    assert r.json() == {"id": ws_id, "title": "Ada notes"}


def test_another_user_gets_404_for_someone_elses_workspace(client: TestClient) -> None:
    sign_in(client)
    ws_id = _create_workspace(client, _user_id(client, "ada@example.com"), "Ada notes")

    # Sign in as Bob in the same client.
    client.cookies.clear()
    client.app.state.google.userinfo = BOB
    sign_in(client)

    r = client.get(f"/_test/workspaces/{ws_id}")
    assert r.status_code == 404
    assert r.json() == {"error": "Workspace not found"}


def test_missing_workspace_is_404(client: TestClient) -> None:
    sign_in(client)
    r = client.get("/_test/workspaces/does-not-exist")
    assert r.status_code == 404
    assert r.json() == {"error": "Workspace not found"}


def test_workspace_check_needs_a_session(client: TestClient) -> None:
    sign_in(client)
    ws_id = _create_workspace(client, _user_id(client, "ada@example.com"), "Ada notes")
    client.cookies.clear()
    r = client.get(f"/_test/workspaces/{ws_id}")
    assert r.status_code == 401


# --- GET /api/user/quota ----------------------------------------------------


def test_quota_requires_a_session(client: TestClient) -> None:
    r = client.get("/api/user/quota")
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


def test_quota_for_a_new_user(client: TestClient) -> None:
    sign_in(client)
    r = client.get("/api/user/quota")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "usage": 0,
        "limit": client.app.state.settings.token_quota_per_user,
        "isExhausted": False,
    }


def test_quota_reports_exhausted_at_the_limit(client: TestClient) -> None:
    sign_in(client)
    limit = client.app.state.settings.token_quota_per_user

    async def use_it_all(db: AsyncSession) -> None:
        await db.execute(
            update(User).where(User.email == "ada@example.com").values(token_usage=limit)
        )

    run_db(client, use_it_all)
    body = client.get("/api/user/quota").json()
    assert body["usage"] == limit
    assert body["isExhausted"] is True


def test_quota_is_per_user(client: TestClient) -> None:
    sign_in(client)

    async def use_some(db: AsyncSession) -> None:
        await db.execute(
            update(User).where(User.email == "ada@example.com").values(token_usage=123)
        )

    run_db(client, use_some)

    client.cookies.clear()
    client.app.state.google.userinfo = BOB
    sign_in(client)
    assert client.get("/api/user/quota").json()["usage"] == 0
