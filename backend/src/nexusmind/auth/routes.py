"""Auth routes. Paths match the Better Auth API the Next.js client already uses."""

import logging
import re
from datetime import UTC, datetime
from typing import Any

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.api.deps import DbSession
from nexusmind.auth.sessions import (
    SESSION_COOKIE_NAME,
    create_session,
    find_session_by_cookie,
    revoke_session,
    verify_cookie,
)
from nexusmind.db.models import Account, User

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("nexusmind.auth")

GOOGLE = "google"
OAUTH_CALLBACK_KEY = "callback_url"
OAUTH_ERROR_CALLBACK_KEY = "error_callback_url"

# Codes the client sign-in page knows (`client/app/sign-in/page.tsx`).
ACCESS_DENIED = "access_denied"
CALLBACK_ERROR = "oauth_callback_error"
_SAFE_ERROR_CODE = re.compile(r"^[a-z_]{1,64}$")


class SignInSocialBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    provider: str
    callback_url: str | None = Field(default=None, alias="callbackURL")
    error_callback_url: str | None = Field(default=None, alias="errorCallbackURL")


def _safe_client_url(value: str | None, client_url: str, fallback: str) -> str:
    """Only send the browser to the client. Anything else uses the fallback."""
    if value and (value == client_url or value.startswith(client_url + "/")):
        return value
    return fallback


def _with_error(url: str, code: str) -> RedirectResponse:
    separator = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{separator}error={code}", status_code=302)


async def insert_user_or_get_existing(db: AsyncSession, email: str, info: dict[str, Any]) -> User:
    """Create the user from the Google profile, or return the row that already has this email.

    The insert runs in a savepoint, so two first logins at the same time do not fail:
    the second one hits the unique email, rolls back the savepoint and reads the row.
    """
    user = User(
        name=str(info.get("name") or email),
        email=email,
        email_verified=True,
        image=info.get("picture"),
    )
    try:
        async with db.begin_nested():
            db.add(user)
    except IntegrityError:
        return (await db.execute(select(User).where(User.email == email))).scalar_one()
    return user


@router.post("/sign-in/social")
async def sign_in_social(request: Request, body: SignInSocialBody) -> JSONResponse:
    settings = request.app.state.settings
    if body.provider != GOOGLE:
        return JSONResponse(
            {"message": "Provider not found", "code": "PROVIDER_NOT_FOUND"},
            status_code=404,
        )
    client_url = settings.client_url
    request.session[OAUTH_CALLBACK_KEY] = _safe_client_url(
        body.callback_url, client_url, client_url
    )
    request.session[OAUTH_ERROR_CALLBACK_KEY] = _safe_client_url(
        body.error_callback_url, client_url, f"{client_url}/sign-in"
    )
    redirect_uri = f"{settings.auth_url}/api/auth/callback/google"
    response = await request.app.state.google.authorize_redirect(request, redirect_uri)
    url = str(response.headers["location"])
    return JSONResponse({"url": url, "redirect": True}, headers={"location": url})


@router.get("/error")
async def auth_error(request: Request, error: str = "") -> RedirectResponse:
    """Landing point for errors with no stored target. Sends the browser to the client."""
    code = error if _SAFE_ERROR_CODE.match(error) else CALLBACK_ERROR
    return _with_error(f"{request.app.state.settings.client_url}/sign-in", code)


@router.get("/callback/google")
async def callback_google(request: Request, db: DbSession) -> RedirectResponse:
    settings = request.app.state.settings
    callback_url: str | None = request.session.pop(OAUTH_CALLBACK_KEY, None)
    error_url: str = request.session.pop(OAUTH_ERROR_CALLBACK_KEY, f"{settings.client_url}/sign-in")
    if callback_url is None:
        # Same as the old server (contract fixture `callback google without code`).
        return _with_error(f"{settings.auth_url}/api/auth/error", "state_not_found")

    try:
        token: dict[str, Any] = await request.app.state.google.authorize_access_token(request)
    except OAuthError as exc:
        request.session.clear()
        if exc.error == ACCESS_DENIED:
            return _with_error(error_url, ACCESS_DENIED)
        logger.warning("Google OAuth failed: %s", exc.error)
        return _with_error(error_url, CALLBACK_ERROR)

    info: dict[str, Any] = token.get("userinfo") or {}
    sub, email = info.get("sub"), info.get("email")
    if not sub or not email or not info.get("email_verified"):
        request.session.clear()
        logger.warning("Google profile rejected: missing sub/email or email not verified")
        return _with_error(error_url, CALLBACK_ERROR)

    account = (
        await db.execute(
            select(Account).where(Account.provider_id == GOOGLE, Account.account_id == str(sub))
        )
    ).scalar_one_or_none()

    if account is not None:
        user = (await db.execute(select(User).where(User.id == account.user_id))).scalar_one()
    else:
        user = await insert_user_or_get_existing(db, str(email), info)
        db.add(Account(account_id=str(sub), provider_id=GOOGLE, user_id=user.id, scope=None))

    secret = settings.auth_secret.get_secret_value()
    await revoke_session(db, request.cookies.get(SESSION_COOKIE_NAME), secret)
    cookie = await create_session(
        db,
        user.id,
        ttl_seconds=settings.session_ttl_seconds,
        secret=secret,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    await db.commit()

    request.session.clear()
    response = RedirectResponse(callback_url, status_code=302)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        cookie,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


def _iso_utc(value: datetime) -> str:
    """Format like Better Auth: UTC with milliseconds, e.g. 2026-12-11T17:40:33.377Z.

    SQLite returns naive datetimes, so a naive value is treated as UTC.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@router.get("/get-session")
async def get_session(request: Request, db: DbSession) -> JSONResponse:
    settings = request.app.state.settings
    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    secret = settings.auth_secret.get_secret_value()
    headers = {"cache-control": "no-store"}

    found = await find_session_by_cookie(db, cookie, secret)
    if found is None:
        response = JSONResponse(None, headers=headers)
        if cookie is not None:
            response.delete_cookie(
                SESSION_COOKIE_NAME,
                path="/",
                httponly=True,
                secure=settings.cookie_secure,
                samesite="lax",
            )
        return response

    session_row, user = found
    body: dict[str, Any] = {
        "session": {
            "expiresAt": _iso_utc(session_row.expires_at),
            "token": verify_cookie(cookie, secret) or "",
            "createdAt": _iso_utc(session_row.created_at),
            "updatedAt": _iso_utc(session_row.updated_at),
            "ipAddress": session_row.ip_address,
            "userAgent": session_row.user_agent,
            "userId": session_row.user_id,
            "id": session_row.id,
        },
        "user": {
            "name": user.name,
            "email": user.email,
            "emailVerified": user.email_verified,
            "image": user.image,
            "createdAt": _iso_utc(user.created_at),
            "updatedAt": _iso_utc(user.updated_at),
            "id": user.id,
        },
    }
    return JSONResponse(body, headers=headers)


@router.post("/sign-out")
async def sign_out(request: Request, db: DbSession) -> JSONResponse:
    settings = request.app.state.settings
    await revoke_session(
        db,
        request.cookies.get(SESSION_COOKIE_NAME),
        settings.auth_secret.get_secret_value(),
    )
    await db.commit()
    response = JSONResponse({"success": True})
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )
    return response
