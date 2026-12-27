"""Conversation endpoints: list, create, messages, delete, and the Phase 0 contract."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import ADA, auth_client, run_db, sign_in
from nexusmind.conversations import service
from nexusmind.conversations.schemas import Citation
from nexusmind.db.models import Conversation, Message, MessageRole, User, Workspace

FIXTURE = Path(__file__).parent / "fixtures" / "contract" / "conversations.json"
JS_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
NOT_FOUND = {"error": "Conversation not found"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with auth_client(ADA) as c:
        sign_in(c)
        yield c


@pytest.fixture
def base(client: TestClient) -> str:
    """The conversations path of a new workspace."""
    return _new_base(client)


def _new_base(client: TestClient) -> str:
    r = client.post("/api/workspaces", json={"title": "WS"})
    assert r.status_code == 201, r.text
    return f"/api/workspaces/{r.json()['id']}/conversations"


def _create(client: TestClient, base: str, **body: Any) -> dict[str, Any]:
    r = client.post(base, json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def _save(client: TestClient, conversation_id: str, *args: Any, **kwargs: Any) -> Message:
    async def run(db: AsyncSession) -> Message:
        return await service.save_message(db, conversation_id, *args, **kwargs)

    message: Message = run_db(client, run)
    return message


def _fixture(name: str) -> dict[str, Any]:
    entries = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return dict(next(e["response"] for e in entries if e["name"] == name))


# --- auth and ownership ---------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"), [("GET", ""), ("POST", ""), ("GET", "/c/messages"), ("DELETE", "/c")]
)
def test_every_route_needs_sign_in(method: str, path: str) -> None:
    with auth_client(ADA) as c:
        r = c.request(method, f"/api/workspaces/x/conversations{path}", json={})
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


@pytest.mark.parametrize(
    ("method", "path"), [("GET", ""), ("POST", ""), ("GET", "/{id}/messages"), ("DELETE", "/{id}")]
)
def test_another_users_workspace_is_not_found(client: TestClient, method: str, path: str) -> None:
    async def create(db: AsyncSession) -> tuple[str, str]:
        bob = User(name="Bob", email="bob@example.com", email_verified=True)
        db.add(bob)
        await db.flush()
        workspace = Workspace(user_id=bob.id, title="Bob's")
        db.add(workspace)
        await db.flush()
        conversation = Conversation(workspace_id=workspace.id)
        db.add(conversation)
        await db.flush()
        return workspace.id, conversation.id

    workspace_id, conversation_id = run_db(client, create)
    path = path.format(id=conversation_id)
    r = client.request(method, f"/api/workspaces/{workspace_id}/conversations{path}", json={})
    assert r.status_code == 404
    assert r.json() == {"error": "Workspace not found"}


# --- create ---------------------------------------------------------------------


def test_create_matches_the_contract(client: TestClient, base: str) -> None:
    expected = _fixture("create")["body"]
    body = _create(client, base, title="  Fixture chat ")
    assert list(body) == list(expected)
    for field in ("title", "summary", "summaryMessageCount", "summarizedAt"):
        assert body[field] == expected[field]
    assert body["workspaceId"] in base
    assert JS_ISO.match(body["createdAt"])
    assert JS_ISO.match(body["updatedAt"])


def test_create_without_a_title(client: TestClient, base: str) -> None:
    assert _create(client, base)["title"] is None


@pytest.mark.parametrize("title", ["   ", "x" * 121, None, 5])
def test_create_rejects_a_bad_title(client: TestClient, base: str, title: Any) -> None:
    r = client.post(base, json={"title": title})
    assert r.status_code == 400
    assert r.json()["error"] == "Validation failed"
    assert list(r.json()["details"]) == ["title"]
    assert client.get(base).json() == []


# --- list -----------------------------------------------------------------------


def test_list_shows_only_this_workspace(client: TestClient, base: str) -> None:
    _create(client, _new_base(client), title="other workspace")
    created = _create(client, base, title="mine")
    r = client.get(base)
    assert r.status_code == 200
    assert r.json() == [created]


def test_a_new_message_moves_the_conversation_to_the_top(client: TestClient, base: str) -> None:
    old = _create(client, base, title="old")
    new = _create(client, base, title="new")

    async def age(db: AsyncSession) -> None:
        for item, hours in ((old, 2), (new, 1)):
            row = await db.get_one(Conversation, item["id"])
            row.updated_at = datetime.now(UTC) - timedelta(hours=hours)

    run_db(client, age)
    assert [c["title"] for c in client.get(base).json()] == ["new", "old"]
    _save(client, old["id"], MessageRole.USER, "hello")
    assert [c["title"] for c in client.get(base).json()] == ["old", "new"]


# --- messages -------------------------------------------------------------------


def test_messages_match_the_contract(client: TestClient, base: str) -> None:
    expected = _fixture("list messages (existing, 1 user msg)")["body"][0]
    conversation = _create(client, base)
    saved = _save(client, conversation["id"], MessageRole.USER, "What is Route 53?")
    r = client.get(f"{base}/{conversation['id']}/messages")
    assert r.status_code == 200
    [body] = r.json()
    assert list(body) == list(expected)
    assert body["id"] == saved.id
    assert body["conversationId"] == conversation["id"]
    assert body["role"] == "USER"
    assert body["content"] == "What is Route 53?"
    assert body["citations"] is None
    assert JS_ISO.match(body["createdAt"])


def test_messages_are_oldest_first(client: TestClient, base: str) -> None:
    conversation = _create(client, base)
    start = datetime(2026, 1, 1, tzinfo=UTC)

    async def add(db: AsyncSession) -> None:
        for minute in (2, 0, 1):
            db.add(
                Message(
                    conversation_id=conversation["id"],
                    role=MessageRole.USER,
                    content=str(minute),
                    created_at=start + timedelta(minutes=minute),
                )
            )

    run_db(client, add)
    rows = client.get(f"{base}/{conversation['id']}/messages").json()
    assert [row["content"] for row in rows] == ["0", "1", "2"]


def test_citations_are_saved_without_empty_fields(client: TestClient, base: str) -> None:
    """The client shows `page` and `url` only when the key exists."""
    conversation = _create(client, base)
    source = Citation(
        source_id="s1",
        source_title="Doc",
        source_type="PDF",
        chunk_id="s1#0",
        chunk_index=0,
        page=2,
        excerpt="text",
        score=0.5,
    )
    web = Citation(source_title="Site", source_type="WEB", url="https://a.example", excerpt="web")
    _save(client, conversation["id"], MessageRole.ASSISTANT, "Answer [1]", citations=[source, web])
    [body] = client.get(f"{base}/{conversation['id']}/messages").json()
    assert body["role"] == "ASSISTANT"
    assert body["citations"] == [
        {
            "sourceId": "s1",
            "sourceTitle": "Doc",
            "sourceType": "PDF",
            "chunkId": "s1#0",
            "chunkIndex": 0,
            "page": 2,
            "excerpt": "text",
            "score": 0.5,
        },
        {
            "sourceTitle": "Site",
            "sourceType": "WEB",
            "url": "https://a.example",
            "excerpt": "web",
        },
    ]


# --- delete and not found -------------------------------------------------------


def test_delete_removes_the_conversation_and_its_messages(client: TestClient, base: str) -> None:
    gone = _create(client, base)
    kept = _create(client, base)
    for item in (gone, kept):
        _save(client, item["id"], MessageRole.USER, "hello")
    r = client.delete(f"{base}/{gone['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert [c["id"] for c in client.get(base).json()] == [kept["id"]]

    async def count(db: AsyncSession) -> int:
        return await db.scalar(select(func.count()).select_from(Message)) or 0

    assert run_db(client, count) == 1


@pytest.mark.parametrize(("method", "suffix"), [("GET", "/messages"), ("DELETE", "")])
def test_a_missing_conversation_is_not_found(
    client: TestClient, base: str, method: str, suffix: str
) -> None:
    r = client.request(method, f"{base}/nonexistent{suffix}")
    assert r.status_code == 404
    assert r.json() == NOT_FOUND == _fixture("conversation messages not found")["body"]


@pytest.mark.parametrize(("method", "suffix"), [("GET", "/messages"), ("DELETE", "")])
def test_a_conversation_of_another_workspace_is_not_found(
    client: TestClient, base: str, method: str, suffix: str
) -> None:
    other = _new_base(client)
    conversation = _create(client, other)
    r = client.request(method, f"{base}/{conversation['id']}{suffix}")
    assert r.status_code == 404
    assert r.json() == NOT_FOUND
    assert len(client.get(other).json()) == 1
