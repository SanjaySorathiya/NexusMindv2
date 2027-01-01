"""The chat route. It streams the AI SDK UI message stream that `useChat` reads."""

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from nexusmind.api.deps import DbSession
from nexusmind.auth.deps import OwnedWorkspace, UserWithQuota
from nexusmind.chat.schemas import REGENERATE, SendMessage, last_user_text
from nexusmind.core.resources import AppResources

router = APIRouter(prefix="/api/workspaces/{workspace_id}/conversations", tags=["chat"])


@router.post("/messages", response_class=StreamingResponse)
async def send_message(
    body: SendMessage,
    request: Request,
    user: UserWithQuota,
    workspace: OwnedWorkspace,
    db: DbSession,
) -> StreamingResponse:
    text = last_user_text(body.messages)
    resources: AppResources = request.app.state.resources
    if resources.chat is None:
        raise RuntimeError("Chat is not configured")
    conversation_id, turn = await resources.chat.begin(
        db,
        workspace,
        text,
        conversation_id=body.conversation_id,
        model=body.model,
        regenerate=body.trigger == REGENERATE,
        web_search=body.web_search,
    )
    return StreamingResponse(
        turn.events(),
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # nginx must not collect the stream
            "X-Vercel-AI-UI-Message-Stream": "v1",
            "X-Conversation-Id": conversation_id,
        },
    )
