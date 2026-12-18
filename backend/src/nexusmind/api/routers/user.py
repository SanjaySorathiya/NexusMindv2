"""User routes. Every route needs a signed-in user."""

from typing import Any

from fastapi import APIRouter, Request

from nexusmind.auth.deps import CurrentUser, require_auth

router = APIRouter(prefix="/api/user", tags=["user"], dependencies=require_auth)


@router.get("/quota")
async def quota(request: Request, user: CurrentUser) -> dict[str, Any]:
    """Lifetime token usage for the user, against the limit from settings."""
    limit: int = request.app.state.settings.token_quota_per_user
    usage = user.token_usage
    return {"usage": usage, "limit": limit, "isExhausted": usage >= limit}
