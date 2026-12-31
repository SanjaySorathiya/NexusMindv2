"""Conversation data access. Workspace ownership is checked by `OwnedWorkspace` before these run."""

from collections.abc import Sequence

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.conversations.schemas import Citation
from nexusmind.core.errors import NotFoundError
from nexusmind.db.models import Conversation, Message, MessageRole, new_id, utcnow


async def list_conversations(db: AsyncSession, workspace_id: str) -> list[Conversation]:
    """Last active first."""
    rows = await db.execute(
        select(Conversation)
        .where(Conversation.workspace_id == workspace_id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    )
    return list(rows.scalars())


async def get_conversation(
    db: AsyncSession, workspace_id: str, conversation_id: str
) -> Conversation:
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id, Conversation.workspace_id == workspace_id
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise NotFoundError("Conversation not found")
    return conversation


async def create_conversation(
    db: AsyncSession,
    workspace_id: str,
    title: str | None = None,
    *,
    conversation_id: str | None = None,
) -> Conversation:
    conversation = Conversation(
        id=conversation_id or new_id(), workspace_id=workspace_id, title=title
    )
    db.add(conversation)
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def list_messages(db: AsyncSession, conversation_id: str) -> list[Message]:
    """Oldest first."""
    rows = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.scalars())


async def save_message(
    db: AsyncSession,
    conversation_id: str,
    role: MessageRole,
    content: str,
    citations: Sequence[Citation] | None = None,
) -> Message:
    """Save one message and mark the conversation as active now."""
    message = Message(
        conversation_id=conversation_id,
        role=role,
        content=content,
        citations=None if citations is None else [item.to_json() for item in citations],
    )
    db.add(message)
    await db.execute(
        update(Conversation).where(Conversation.id == conversation_id).values(updated_at=utcnow())
    )
    await db.commit()
    await db.refresh(message)
    return message


async def delete_conversation(db: AsyncSession, conversation_id: str) -> None:
    """Delete the row. Its messages go by ON DELETE CASCADE."""
    await db.execute(delete(Conversation).where(Conversation.id == conversation_id))
    await db.commit()
