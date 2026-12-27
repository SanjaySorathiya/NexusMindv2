"""Conversation routes. Every route needs a signed-in user. Paths match the old Express server."""

from fastapi import APIRouter, Response, status

from nexusmind.api.deps import DbSession
from nexusmind.auth.deps import OwnedWorkspace, require_auth
from nexusmind.conversations import service
from nexusmind.conversations.schemas import ConversationCreate, ConversationOut, MessageOut

router = APIRouter(
    prefix="/api/workspaces/{workspace_id}/conversations",
    tags=["conversations"],
    dependencies=require_auth,
)


@router.get("", response_model=list[ConversationOut])
async def list_conversations(workspace: OwnedWorkspace, db: DbSession) -> list[ConversationOut]:
    rows = await service.list_conversations(db, workspace.id)
    return [ConversationOut.model_validate(row) for row in rows]


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ConversationOut)
async def create_conversation(
    body: ConversationCreate, workspace: OwnedWorkspace, db: DbSession
) -> ConversationOut:
    row = await service.create_conversation(db, workspace.id, body.title)
    return ConversationOut.model_validate(row)


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str, workspace: OwnedWorkspace, db: DbSession
) -> list[MessageOut]:
    conversation = await service.get_conversation(db, workspace.id, conversation_id)
    rows = await service.list_messages(db, conversation.id)
    return [MessageOut.model_validate(row) for row in rows]


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str, workspace: OwnedWorkspace, db: DbSession
) -> Response:
    conversation = await service.get_conversation(db, workspace.id, conversation_id)
    await service.delete_conversation(db, conversation.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
