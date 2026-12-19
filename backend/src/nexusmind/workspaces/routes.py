"""Workspace routes. Every route needs a signed-in user. Paths match the old Express server."""

from fastapi import APIRouter, Request, Response, status

from nexusmind.api.deps import DbSession
from nexusmind.auth.deps import CurrentUser, OwnedWorkspace, require_auth
from nexusmind.workspaces import service
from nexusmind.workspaces.schemas import WorkspaceCreate, WorkspaceOut, WorkspaceUpdate

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"], dependencies=require_auth)


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(user: CurrentUser, db: DbSession) -> list[WorkspaceOut]:
    """The user's workspaces, last updated first."""
    rows = await service.list_for_user(db, user.id)
    return [WorkspaceOut.model_validate(row) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED, response_model=WorkspaceOut)
async def create_workspace(body: WorkspaceCreate, user: CurrentUser, db: DbSession) -> WorkspaceOut:
    return WorkspaceOut.model_validate(await service.create(db, user.id, body))


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(workspace: OwnedWorkspace) -> WorkspaceOut:
    return WorkspaceOut.model_validate(workspace)


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
async def update_workspace(
    body: WorkspaceUpdate, workspace: OwnedWorkspace, db: DbSession
) -> WorkspaceOut:
    return WorkspaceOut.model_validate(await service.update(db, workspace, body))


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(request: Request, workspace: OwnedWorkspace, db: DbSession) -> Response:
    """Delete the Pinecone namespace (best effort), then the row. Same order as the old server."""
    await service.delete_vectors(
        request.app.state.resources.pinecone,
        request.app.state.settings.pinecone_index,
        workspace.id,
    )
    await service.remove(db, workspace.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
