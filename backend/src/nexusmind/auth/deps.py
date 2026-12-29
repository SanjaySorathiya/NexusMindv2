"""Auth dependencies: the signed-in user, protected routers, and workspace ownership.

Use them like this:
- A route that needs the user: `user: CurrentUser`
- A whole router that needs sign-in: `APIRouter(dependencies=require_auth)`
- A route that spends AI tokens: `user: UserWithQuota` (402 when the budget is used up)
- A route on one workspace: `ws: OwnedWorkspace` (404 if the workspace is not the user's)
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select

from nexusmind.api.deps import DbSession
from nexusmind.auth.sessions import SESSION_COOKIE_NAME, find_user_by_cookie
from nexusmind.core.quota import ensure_quota
from nexusmind.db.models import User, Workspace


async def get_current_user(request: Request, db: DbSession) -> User:
    """Return the signed-in user, or raise 401."""
    settings = request.app.state.settings
    user = await find_user_by_cookie(
        db,
        request.cookies.get(SESSION_COOKIE_NAME),
        settings.auth_secret.get_secret_value(),
    )
    if user is None:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
require_auth = [Depends(get_current_user)]


async def get_user_with_quota(request: Request, user: CurrentUser) -> User:
    ensure_quota(user, request.app.state.settings.token_quota_per_user)
    return user


UserWithQuota = Annotated[User, Depends(get_user_with_quota)]


async def get_owned_workspace(
    workspace_id: str,
    user: CurrentUser,
    db: DbSession,
) -> Workspace:
    """Return the workspace if the signed-in user owns it. Otherwise 404 (no hint it exists)."""
    workspace = (
        await db.execute(
            select(Workspace).where(
                Workspace.id == workspace_id,
                Workspace.user_id == user.id,
            )
        )
    ).scalar_one_or_none()
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return workspace


OwnedWorkspace = Annotated[Workspace, Depends(get_owned_workspace)]
