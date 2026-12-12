"""Models ported from the Prisma schema (see tests/fixtures/contract/schema.prisma)."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from nexusmind.db.base import Base
from nexusmind.db.models import (
    Account,
    ArtifactStatus,
    ArtifactType,
    AuthSession,
    Conversation,
    LearningArtifact,
    Message,
    MessageRole,
    Source,
    SourceChunk,
    SourceStatus,
    SourceType,
    User,
    Workspace,
)


async def make_user(db: AsyncSession, email: str = "a@example.com") -> User:
    user = User(name="Ada", email=email)
    db.add(user)
    await db.commit()
    return user


async def make_workspace(db: AsyncSession, user: User) -> Workspace:
    workspace = Workspace(user_id=user.id, title="Physics")
    db.add(workspace)
    await db.commit()
    return workspace


def test_table_names_match_prisma_map() -> None:
    assert set(Base.metadata.tables) == {
        "user",
        "session",
        "account",
        "workspace",
        "source",
        "source_chunk",
        "conversation",
        "message",
        "learning_artifact",
    }


def test_enum_values() -> None:
    assert {e.name for e in SourceType} == {
        "PDF",
        "WEBSITE",
        "YOUTUBE",
        "TEXT",
        "MARKDOWN",
        "GOOGLE_DRIVE",
    }
    assert {e.name for e in SourceStatus} == {"PENDING", "PROCESSING", "READY", "FAILED"}
    assert {e.name for e in MessageRole} == {"USER", "ASSISTANT"}
    assert {e.name for e in ArtifactType} == {
        "SUMMARY",
        "TAKEAWAYS",
        "FLASHCARDS",
        "QUIZ",
        "MINDMAP",
        "REPORT",
    }
    assert {e.name for e in ArtifactStatus} == {"PENDING", "PROCESSING", "READY", "FAILED"}


async def test_user_defaults(db: AsyncSession) -> None:
    user = await make_user(db)
    assert user.id
    assert user.token_usage == 0
    assert user.email_verified is False
    assert user.created_at is not None


async def test_workspace_defaults_and_unique_ids(db: AsyncSession) -> None:
    user = await make_user(db)
    first = await make_workspace(db, user)
    second = await make_workspace(db, user)
    assert first.id != second.id
    assert first.default_model == "gpt-4o-mini"


async def test_source_defaults_and_json_roundtrip(db: AsyncSession) -> None:
    user = await make_user(db)
    workspace = await make_workspace(db, user)
    source = Source(
        workspace_id=workspace.id,
        type=SourceType.PDF,
        title="Notes",
        meta={"pages": 3, "tags": ["a", "b"]},
    )
    db.add(source)
    await db.commit()
    db.expire_all()

    loaded = (await db.execute(select(Source))).scalar_one()
    assert loaded.status is SourceStatus.PENDING
    assert loaded.type is SourceType.PDF
    assert loaded.meta == {"pages": 3, "tags": ["a", "b"]}


async def test_artifact_source_ids_roundtrip(db: AsyncSession) -> None:
    user = await make_user(db)
    workspace = await make_workspace(db, user)
    artifact = LearningArtifact(
        workspace_id=workspace.id,
        type=ArtifactType.QUIZ,
        title="Quiz",
        source_ids=["s1", "s2"],
        content={"questions": []},
    )
    db.add(artifact)
    await db.commit()
    db.expire_all()

    loaded = (await db.execute(select(LearningArtifact))).scalar_one()
    assert loaded.source_ids == ["s1", "s2"]
    assert loaded.status is ArtifactStatus.PENDING


async def test_updated_at_moves_on_update(db: AsyncSession) -> None:
    user = await make_user(db)
    workspace = await make_workspace(db, user)
    # Start from a fixed old time. The Windows clock can repeat the same microsecond.
    old = datetime(2000, 1, 1, tzinfo=UTC)
    workspace.updated_at = old
    await db.commit()
    assert workspace.updated_at == old

    workspace.title = "Chemistry"
    await db.commit()
    assert workspace.updated_at > old


async def test_email_is_unique(db: AsyncSession) -> None:
    await make_user(db, "same@example.com")
    db.add(User(name="Other", email="same@example.com"))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_chunk_index_is_unique_per_source(db: AsyncSession) -> None:
    user = await make_user(db)
    workspace = await make_workspace(db, user)
    source = Source(workspace_id=workspace.id, type=SourceType.TEXT, title="T")
    db.add(source)
    await db.commit()
    db.add_all(
        [
            SourceChunk(source_id=source.id, index=0, content="a"),
            SourceChunk(source_id=source.id, index=0, content="b"),
        ]
    )
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_deleting_a_workspace_removes_everything_under_it(db: AsyncSession) -> None:
    user = await make_user(db)
    workspace = await make_workspace(db, user)
    source = Source(workspace_id=workspace.id, type=SourceType.TEXT, title="T")
    conversation = Conversation(workspace_id=workspace.id)
    db.add_all([source, conversation])
    await db.commit()
    db.add_all(
        [
            SourceChunk(source_id=source.id, index=0, content="a"),
            Message(conversation_id=conversation.id, role=MessageRole.USER, content="hi"),
            LearningArtifact(workspace_id=workspace.id, type=ArtifactType.SUMMARY, title="S"),
        ]
    )
    await db.commit()

    # A bulk delete skips the ORM, so only the database cascade can remove the children.
    await db.execute(delete(Workspace).where(Workspace.id == workspace.id))
    await db.commit()

    for model in (Source, SourceChunk, Conversation, Message, LearningArtifact):
        assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0


async def test_deleting_a_user_removes_sessions_accounts_and_workspaces(db: AsyncSession) -> None:
    user = await make_user(db)
    await make_workspace(db, user)
    db.add_all(
        [
            AuthSession(user_id=user.id, token="t", expires_at=user.created_at),  # noqa: S106
            Account(user_id=user.id, account_id="g-1", provider_id="google"),
        ]
    )
    await db.commit()

    await db.execute(delete(User).where(User.id == user.id))
    await db.commit()

    for model in (AuthSession, Account, Workspace):
        assert (await db.execute(select(func.count()).select_from(model))).scalar_one() == 0
