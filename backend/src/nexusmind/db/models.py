"""SQLAlchemy models, ported from the old Prisma schema.

Table names match the old `@@map` names. Column names are snake_case.
IDs are UUID strings made in Python. Times are timezone-aware.
Relationships use `lazy="raise"`: load them on purpose with `selectinload`.
"""

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from nexusmind.db.base import Base, JsonType, StringListType


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class SourceType(enum.StrEnum):
    PDF = "PDF"
    WEBSITE = "WEBSITE"
    YOUTUBE = "YOUTUBE"
    TEXT = "TEXT"
    MARKDOWN = "MARKDOWN"
    GOOGLE_DRIVE = "GOOGLE_DRIVE"  # new, used from Phase 4


class SourceStatus(enum.StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"


class MessageRole(enum.StrEnum):
    USER = "USER"
    ASSISTANT = "ASSISTANT"


class ArtifactType(enum.StrEnum):
    SUMMARY = "SUMMARY"
    TAKEAWAYS = "TAKEAWAYS"
    FLASHCARDS = "FLASHCARDS"
    QUIZ = "QUIZ"
    MINDMAP = "MINDMAP"
    REPORT = "REPORT"


class ArtifactStatus(enum.StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), onupdate=utcnow
    )


def _children(back_populates: str) -> Mapped[list[Any]]:
    """A one-to-many side. The database cascade deletes the rows."""
    return relationship(
        back_populates=back_populates,
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="raise",
    )


class User(Base):
    __tablename__ = "user"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String, unique=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    image: Mapped[str | None] = mapped_column(String)
    token_usage: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    sessions: Mapped[list["AuthSession"]] = _children("user")
    accounts: Mapped[list["Account"]] = _children("user")
    workspaces: Mapped[list["Workspace"]] = _children("user")


class AuthSession(Base):
    """Table `session`. Named `AuthSession` so it does not clash with the SQLAlchemy session."""

    __tablename__ = "session"
    __table_args__ = (Index("ix_session_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    token: Mapped[str] = mapped_column(String, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ip_address: Mapped[str | None] = mapped_column(String)
    user_agent: Mapped[str | None] = mapped_column(String)
    user_id: Mapped[str] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    user: Mapped[User] = relationship(back_populates="sessions", lazy="raise")


class Account(Base):
    __tablename__ = "account"
    __table_args__ = (Index("ix_account_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    account_id: Mapped[str] = mapped_column(String)
    provider_id: Mapped[str] = mapped_column(String)
    user_id: Mapped[str] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    access_token: Mapped[str | None] = mapped_column(String)
    refresh_token: Mapped[str | None] = mapped_column(String)
    id_token: Mapped[str | None] = mapped_column(String)
    access_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refresh_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scope: Mapped[str | None] = mapped_column(String)
    password: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    user: Mapped[User] = relationship(back_populates="accounts", lazy="raise")


class Workspace(Base):
    __tablename__ = "workspace"
    __table_args__ = (Index("ix_workspace_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String)
    icon: Mapped[str | None] = mapped_column(String)
    default_model: Mapped[str | None] = mapped_column(
        String, default="gpt-4o-mini", server_default="gpt-4o-mini"
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    user: Mapped[User] = relationship(back_populates="workspaces", lazy="raise")
    sources: Mapped[list["Source"]] = _children("workspace")
    conversations: Mapped[list["Conversation"]] = _children("workspace")
    artifacts: Mapped[list["LearningArtifact"]] = _children("workspace")


class Source(Base):
    __tablename__ = "source"
    __table_args__ = (
        Index("ix_source_workspace_id", "workspace_id"),
        Index("ix_source_workspace_id_type", "workspace_id", "type"),
        Index("ix_source_workspace_id_status", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspace.id", ondelete="CASCADE"))
    type: Mapped[SourceType] = mapped_column(Enum(SourceType, name="source_type"))
    title: Mapped[str] = mapped_column(String)
    content: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(String)
    status: Mapped[SourceStatus] = mapped_column(
        Enum(SourceStatus, name="source_status"),
        default=SourceStatus.PENDING,
        server_default=SourceStatus.PENDING.value,
    )
    # `metadata` is reserved on declarative classes, so the attribute is `meta`.
    meta: Mapped[dict[str, Any] | None] = mapped_column("metadata", JsonType)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    workspace: Mapped[Workspace] = relationship(back_populates="sources", lazy="raise")
    chunks: Mapped[list["SourceChunk"]] = _children("source")


class SourceChunk(Base):
    __tablename__ = "source_chunk"
    __table_args__ = (
        UniqueConstraint("source_id", "index", name="uq_source_chunk_source_id_index"),
        Index("ix_source_chunk_source_id", "source_id"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(ForeignKey("source.id", ondelete="CASCADE"))
    index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[dict[str, Any] | None] = mapped_column("metadata", JsonType)
    created_at: Mapped[datetime] = _created_at()

    source: Mapped[Source] = relationship(back_populates="chunks", lazy="raise")


class Conversation(Base):
    __tablename__ = "conversation"
    __table_args__ = (
        Index("ix_conversation_workspace_id", "workspace_id"),
        Index("ix_conversation_workspace_id_updated_at", "workspace_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspace.id", ondelete="CASCADE"))
    title: Mapped[str | None] = mapped_column(String)
    summary: Mapped[str | None] = mapped_column(Text)
    summary_message_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    summarized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    workspace: Mapped[Workspace] = relationship(back_populates="conversations", lazy="raise")
    messages: Mapped[list["Message"]] = _children("conversation")


class Message(Base):
    __tablename__ = "message"
    __table_args__ = (
        Index("ix_message_conversation_id", "conversation_id"),
        Index("ix_message_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversation.id", ondelete="CASCADE"))
    role: Mapped[MessageRole] = mapped_column(Enum(MessageRole, name="message_role"))
    content: Mapped[str] = mapped_column(Text)
    citations: Mapped[list[Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = _created_at()

    conversation: Mapped[Conversation] = relationship(back_populates="messages", lazy="raise")


class LearningArtifact(Base):
    __tablename__ = "learning_artifact"
    __table_args__ = (
        Index("ix_learning_artifact_workspace_id", "workspace_id"),
        Index("ix_learning_artifact_workspace_id_type", "workspace_id", "type"),
        Index("ix_learning_artifact_workspace_id_status", "workspace_id", "status"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspace.id", ondelete="CASCADE"))
    type: Mapped[ArtifactType] = mapped_column(Enum(ArtifactType, name="artifact_type"))
    title: Mapped[str] = mapped_column(String)
    content: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    source_ids: Mapped[list[str]] = mapped_column(StringListType, default=list)
    status: Mapped[ArtifactStatus] = mapped_column(
        Enum(ArtifactStatus, name="artifact_status"),
        default=ArtifactStatus.PENDING,
        server_default=ArtifactStatus.PENDING.value,
    )
    meta: Mapped[dict[str, Any] | None] = mapped_column("metadata", JsonType)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()

    workspace: Mapped[Workspace] = relationship(back_populates="artifacts", lazy="raise")
