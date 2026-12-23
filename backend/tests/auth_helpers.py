"""Shared helpers for auth tests: a fake Google client and a SQLite-backed app. No network."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.api.app import create_app
from nexusmind.core.config import TestSettings
from nexusmind.core.resources import AppResources
from nexusmind.db.base import Base
from nexusmind.db.session import create_engine, create_session_factory

CLIENT_URL = "http://localhost:3001"
AUTH_URL = "http://localhost:8081"
ADA: dict[str, Any] = {
    "sub": "google-ada",
    "email": "ada@example.com",
    "email_verified": True,
    "name": "Ada",
    "picture": None,
}
BOB: dict[str, Any] = {
    "sub": "google-bob",
    "email": "bob@example.com",
    "email_verified": True,
    "name": "Bob",
    "picture": None,
}


GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth?fake=1"


class FakeGoogle:
    """Stands in for the Authlib Google client.

    With `userinfo=None` the token exchange fails with `OAuthError(error)`, as Authlib does.
    """

    def __init__(self, userinfo: dict[str, Any] | None, error: str = "mismatching_state") -> None:
        self.userinfo = userinfo
        self.error = error
        self.redirect_uris: list[str] = []

    async def authorize_redirect(self, request: Any, redirect_uri: str, **_: Any) -> Any:
        self.redirect_uris.append(redirect_uri)
        return RedirectResponse(GOOGLE_AUTH_URL, status_code=302)

    async def authorize_access_token(self, request: Any, **_: Any) -> dict[str, Any]:
        if self.userinfo is None:
            raise OAuthError(error=self.error, description="fake")
        return {"userinfo": self.userinfo}


async def sqlite_resources(settings: Any) -> AppResources:
    engine = create_engine("sqlite+aiosqlite://")

    # SQLite ignores foreign keys unless asked, so ON DELETE CASCADE would not run.
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return AppResources(db_engine=engine, db_session_factory=create_session_factory(engine))


@contextmanager
def auth_client(
    userinfo: dict[str, Any] | None, routers: tuple[APIRouter, ...] = ()
) -> Iterator[TestClient]:
    app = create_app(
        TestSettings(client_url=CLIENT_URL, auth_url=AUTH_URL),
        resource_factory=sqlite_resources,
    )
    for router in routers:
        app.include_router(router)
    app.state.google = FakeGoogle(userinfo)
    with TestClient(app, follow_redirects=False) as client:
        yield client


def start_sign_in(client: TestClient, **body: Any) -> None:
    """Call sign-in/social (stores the OAuth state). Extra keys go into the JSON body."""
    r = client.post(
        "/api/auth/sign-in/social",
        json={"provider": "google", "callbackURL": f"{CLIENT_URL}/", **body},
    )
    assert r.status_code == 200


def sign_in(client: TestClient) -> None:
    """Full login: sign-in/social, then the Google callback."""
    start_sign_in(client)
    r = client.get("/api/auth/callback/google?code=x&state=y")
    assert r.status_code == 302


def run_db(client: TestClient, fn: Callable[[AsyncSession], Any]) -> Any:
    """Run a database function on the app's own event loop, then commit."""

    async def run() -> Any:
        async with client.app.state.resources.db_session_factory() as db:
            result = await fn(db)
            await db.commit()
            return result

    return client.portal.call(run)  # type: ignore[union-attr]
