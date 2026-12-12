"""Shared FastAPI dependencies."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.core.resources import AppResources


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request.

    It does not commit for you. Call `await db.commit()` in the route or service.
    Anything not committed is rolled back when the session closes.
    """
    resources: AppResources = request.app.state.resources
    if resources.db_session_factory is None:
        raise RuntimeError("Database is not configured")
    async with resources.db_session_factory() as session:
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db)]
