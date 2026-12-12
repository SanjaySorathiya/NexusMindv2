from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.db.models import User, Workspace
from nexusmind.db.seed import DEMO_USER_ID, DEMO_WORKSPACE_ID, seed_demo


async def test_seed_creates_demo_data(db: AsyncSession) -> None:
    assert await seed_demo(db) is True
    workspace = await db.get(Workspace, DEMO_WORKSPACE_ID)
    assert workspace is not None
    assert workspace.user_id == DEMO_USER_ID


async def test_seed_is_idempotent(db: AsyncSession) -> None:
    await seed_demo(db)
    assert await seed_demo(db) is False
    assert await db.scalar(select(func.count()).select_from(User)) == 1
    assert await db.scalar(select(func.count()).select_from(Workspace)) == 1
