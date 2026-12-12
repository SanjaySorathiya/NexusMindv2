"""Seed a demo user and workspace. Safe to run many times (it never duplicates).

Run: `python -m nexusmind.db.seed`. Auth arrives in Phase 2, so until then the demo
data gives the API something to read.
"""

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.core.config import get_settings
from nexusmind.core.logging import configure_logging
from nexusmind.db.models import User, Workspace
from nexusmind.db.session import create_engine, create_session_factory

logger = logging.getLogger("nexusmind.seed")

DEMO_USER_ID = "demo-user"
DEMO_WORKSPACE_ID = "demo-workspace"


async def seed_demo(db: AsyncSession) -> bool:
    """Create the demo user and workspace if missing. Returns True if anything was added."""
    added = False
    if await db.get(User, DEMO_USER_ID) is None:
        db.add(
            User(
                id=DEMO_USER_ID,
                name="Demo User",
                email="demo@nexusmind.local",
                email_verified=True,
            )
        )
        added = True
    if await db.get(Workspace, DEMO_WORKSPACE_ID) is None:
        db.add(
            Workspace(
                id=DEMO_WORKSPACE_ID,
                user_id=DEMO_USER_ID,
                title="Demo Workspace",
                description="Sample workspace created by the seed script.",
            )
        )
        added = True
    await db.commit()
    return added


async def _amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings.database_url)
    try:
        async with create_session_factory(engine)() as db:
            added = await seed_demo(db)
        logger.info("Demo data %s", "created" if added else "already there")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_amain())
