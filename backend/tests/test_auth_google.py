"""Google sign-in flow with a fake Google client (no network).

Routes:
- POST /api/auth/sign-in/social    login (returns the Google URL)
- GET  /api/auth/callback/google   Google redirects back here
- GET  /api/auth/error             sends the browser to the client sign-in page
- POST /api/auth/sign-out          logout

Error codes match what `client/app/sign-in/page.tsx` shows:
`access_denied` (user cancelled) and `oauth_callback_error` (anything else).
"""

from collections.abc import Callable, Iterator
from contextlib import ExitStack
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import (
    ADA,
    AUTH_URL,
    CLIENT_URL,
    GOOGLE_AUTH_URL,
    auth_client,
    run_db,
    start_sign_in,
)
from nexusmind.auth.routes import insert_user_or_get_existing
from nexusmind.auth.sessions import SESSION_COOKIE_NAME
from nexusmind.db.models import Account, AuthSession, User

SIGN_IN_PAGE = f"{CLIENT_URL}/sign-in"
CALLBACK = "/api/auth/callback/google?code=x&state=y"


@pytest.fixture
def make_client() -> Iterator[Callable[..., TestClient]]:
    with ExitStack() as stack:

        def build(userinfo: dict[str, Any] | None, error: str = "mismatching_state") -> TestClient:
            client = stack.enter_context(auth_client(userinfo))
            client.app.state.google.error = error
            return client

        yield build


def _count(client: TestClient, model: Any) -> int:
    async def run(db: AsyncSession) -> int:
        return int((await db.execute(select(func.count()).select_from(model))).scalar_one())

    return int(run_db(client, run))


# --- Login -----------------------------------------------------------------


def test_sign_in_returns_the_google_url(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    r = client.post(
        "/api/auth/sign-in/social",
        json={"provider": "google", "callbackURL": f"{CLIENT_URL}/"},
    )
    assert r.status_code == 200
    assert r.json() == {"url": GOOGLE_AUTH_URL, "redirect": True}
    assert r.headers["location"] == GOOGLE_AUTH_URL


def test_sign_in_uses_the_auth_url_for_the_callback(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    start_sign_in(client)
    assert client.app.state.google.redirect_uris == [f"{AUTH_URL}/api/auth/callback/google"]


def test_unknown_provider_is_rejected(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    r = client.post(
        "/api/auth/sign-in/social",
        json={"provider": "nope", "callbackURL": f"{CLIENT_URL}/"},
    )
    assert r.status_code == 404
    assert r.json() == {"message": "Provider not found", "code": "PROVIDER_NOT_FOUND"}


# --- Callback: success -----------------------------------------------------


def test_successful_login_creates_user_account_and_session(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    start_sign_in(client, callbackURL=f"{CLIENT_URL}/workspace/abc")
    r = client.get(CALLBACK)

    assert r.status_code == 302
    assert r.headers["location"] == f"{CLIENT_URL}/workspace/abc"
    set_cookie = r.headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE_NAME}=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    async def rows(db: AsyncSession) -> tuple[User, Account]:
        user = (await db.execute(select(User))).scalar_one()
        account = (await db.execute(select(Account))).scalar_one()
        return user, account

    user, account = run_db(client, rows)
    assert user.email == "ada@example.com"
    assert user.name == "Ada"
    assert user.email_verified is True
    assert user.token_usage == 0
    assert account.provider_id == "google"
    assert account.account_id == "google-ada"
    assert account.user_id == user.id
    assert _count(client, AuthSession) == 1


def test_second_login_reuses_the_same_user(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    for _ in range(2):
        start_sign_in(client)
        client.get(CALLBACK)

    assert _count(client, User) == 1
    assert _count(client, Account) == 1


def test_login_replaces_the_old_session(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    for _ in range(2):
        start_sign_in(client)
        client.get(CALLBACK)

    assert _count(client, AuthSession) == 1


def test_callback_url_outside_the_client_is_replaced(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    start_sign_in(client, callbackURL="https://evil.example/steal")
    assert client.get(CALLBACK).headers["location"] == CLIENT_URL


async def test_insert_user_returns_the_existing_user_on_email_conflict(db: AsyncSession) -> None:
    """Two first logins at once: the second insert hits the unique email and reuses the row."""
    existing = User(name="Ada", email="ada@example.com", email_verified=True)
    db.add(existing)
    await db.commit()

    user = await insert_user_or_get_existing(db, "ada@example.com", ADA)
    await db.commit()

    assert user.id == existing.id
    count = (await db.execute(select(func.count()).select_from(User))).scalar_one()
    assert count == 1


# --- Callback: errors ------------------------------------------------------


def test_callback_without_sign_in_redirects_to_error(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    r = client.get("/api/auth/callback/google")
    assert r.status_code == 302
    assert r.headers["location"] == f"{AUTH_URL}/api/auth/error?error=state_not_found"


def test_error_route_sends_the_browser_to_the_client_sign_in_page(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    r = client.get("/api/auth/error?error=state_not_found")
    assert r.status_code == 302
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=state_not_found"


def test_error_route_drops_unsafe_codes(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    r = client.get("/api/auth/error", params={"error": "<script>alert(1)</script>"})
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=oauth_callback_error"


def test_cancelled_google_login_reports_access_denied(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(None, error="access_denied")
    start_sign_in(client)
    r = client.get(CALLBACK)
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=access_denied"


def test_callback_failure_goes_to_the_error_callback_url(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(None)
    start_sign_in(client, errorCallbackURL=f"{CLIENT_URL}/sign-in")
    r = client.get(CALLBACK)
    assert r.status_code == 302
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=oauth_callback_error"


def test_error_callback_url_outside_the_client_is_replaced(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(None)
    start_sign_in(client, errorCallbackURL="https://evil.example/phish")
    r = client.get(CALLBACK)
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=oauth_callback_error"


def test_unverified_google_email_is_rejected(make_client: Callable[..., TestClient]) -> None:
    client = make_client({**ADA, "email_verified": False})
    start_sign_in(client)
    r = client.get(CALLBACK)
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=oauth_callback_error"
    assert _count(client, User) == 0


@pytest.mark.parametrize("missing", ["sub", "email"])
def test_profile_without_required_fields_is_rejected(
    make_client: Callable[..., TestClient], missing: str
) -> None:
    profile = {k: v for k, v in ADA.items() if k != missing}
    client = make_client(profile)
    start_sign_in(client)
    r = client.get(CALLBACK)
    assert r.status_code == 302
    assert r.headers["location"] == f"{SIGN_IN_PAGE}?error=oauth_callback_error"
    assert _count(client, User) == 0


# --- Logout ----------------------------------------------------------------


def test_sign_out_deletes_the_session_and_clears_the_cookie(
    make_client: Callable[..., TestClient],
) -> None:
    client = make_client(ADA)
    start_sign_in(client)
    client.get(CALLBACK)
    assert _count(client, AuthSession) == 1

    r = client.post("/api/auth/sign-out", json={})
    assert r.status_code == 200
    assert r.json() == {"success": True}
    assert _count(client, AuthSession) == 0
    assert "max-age=0" in r.headers["set-cookie"].lower()


def test_sign_out_without_cookie_still_succeeds(make_client: Callable[..., TestClient]) -> None:
    client = make_client(ADA)
    r = client.post("/api/auth/sign-out", json={})
    assert r.status_code == 200
    assert r.json() == {"success": True}
