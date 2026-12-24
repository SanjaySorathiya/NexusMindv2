"""Workspace data access. Ownership is checked by `OwnedWorkspace` before these run."""

import logging

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.db.models import Workspace
from nexusmind.vectorstore import VectorStore, VectorStoreError
from nexusmind.workspaces.schemas import WorkspaceCreate, WorkspaceUpdate

logger = logging.getLogger("nexusmind.workspaces")


async def list_for_user(db: AsyncSession, user_id: str) -> list[Workspace]:
    rows = await db.execute(
        select(Workspace).where(Workspace.user_id == user_id).order_by(Workspace.updated_at.desc())
    )
    return list(rows.scalars())


async def create(db: AsyncSession, user_id: str, data: WorkspaceCreate) -> Workspace:
    workspace = Workspace(user_id=user_id, **data.model_dump(exclude_unset=True))
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def update(db: AsyncSession, workspace: Workspace, data: WorkspaceUpdate) -> Workspace:
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(workspace, field, value)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def delete_vectors(vectors: VectorStore | None, workspace_id: str) -> None:
    """Delete the workspace's Pinecone namespace. Best effort: errors are logged, not raised."""
    if vectors is None:
        logger.warning("Pinecone not configured, namespace %s not deleted", workspace_id)
        return
    try:
        await vectors.delete_workspace(workspace_id)
    except VectorStoreError:
        logger.error("Failed to delete Pinecone namespace %s", workspace_id)


async def remove(db: AsyncSession, workspace_id: str) -> None:
    """Delete the row. Sources, chunks, conversations and artifacts go by ON DELETE CASCADE."""
    await db.execute(delete(Workspace).where(Workspace.id == workspace_id))
    await db.commit()
