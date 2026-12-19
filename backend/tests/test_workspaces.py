"""Workspace endpoints: CRUD, validation, ownership, Pinecone cleanup, and the Phase 0 contract."""

import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pinecone.exceptions import NotFoundException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import ADA, auth_client, run_db, sign_in
from nexusmind.db.models import User, Workspace
from nexusmind.workspaces.schemas import to_js_iso

FIXTURE = Path(__file__).parent / "fixtures" / "contract" / "workspaces.json"
JS_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
FIELDS = {"id", "title", "description", "icon", "defaultModel", "createdAt", "updatedAt"}


class FakeIndex:
    def __init__(self, owner: "FakePinecone") -> None:
        self.owner = owner

    def delete(self, *, delete_all: bool = False, namespace: str = "", **_: Any) -> None:
        if self.owner.error is not None:
            raise self.owner.error
        self.owner.deleted.append((delete_all, namespace))


class FakePinecone:
    def __init__(self) -> None:
        self.deleted: list[tuple[bool, str]] = []
        self.index_names: list[str] = []
        self.error: Exception | None = None

    def Index(self, name: str) -> FakeIndex:  # noqa: N802  (same name as the SDK)
        self.index_names.append(name)
        return FakeIndex(self)


@pytest.fixture
def pinecone() -> FakePinecone:
    return FakePinecone()


@pytest.fixture
def client(pinecone: FakePinecone) -> Iterator[TestClient]:
    with auth_client(ADA) as c:
        c.app.state.resources.pinecone = pinecone  # type: ignore[attr-defined]
        sign_in(c)
        yield c


def _other_user_workspace(client: TestClient) -> str:
    """A workspace owned by someone else."""

    async def create(db: AsyncSession) -> str:
        bob = User(name="Bob", email="bob@example.com", email_verified=True)
        db.add(bob)
        await db.flush()
        ws = Workspace(user_id=bob.id, title="Bob's")
        db.add(ws)
        await db.flush()
        return str(ws.id)

    return str(run_db(client, create))


def _create(client: TestClient, **body: Any) -> dict[str, Any]:
    r = client.post("/api/workspaces", json={"title": "WS", **body})
    assert r.status_code == 201, r.text
    return dict(r.json())


# --- auth ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/workspaces"),
        ("POST", "/api/workspaces"),
        ("GET", "/api/workspaces/x"),
        ("PATCH", "/api/workspaces/x"),
        ("DELETE", "/api/workspaces/x"),
    ],
)
def test_every_route_needs_sign_in(method: str, path: str) -> None:
    with auth_client(ADA) as c:
        r = c.request(method, path, json={"title": "x"})
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


# --- list ---------------------------------------------------------------------


def test_list_is_empty_for_a_new_user(client: TestClient) -> None:
    r = client.get("/api/workspaces")
    assert r.status_code == 200
    assert r.json() == []


def test_list_shows_only_own_workspaces_newest_update_first(client: TestClient) -> None:
    _other_user_workspace(client)
    first = _create(client, title="first")
    second = _create(client, title="second")
    client.patch(f"/api/workspaces/{first['id']}", json={"title": "first, edited"})

    titles = [w["title"] for w in client.get("/api/workspaces").json()]
    assert titles == ["first, edited", "second"]
    assert second["id"] != first["id"]


# --- create -------------------------------------------------------------------


def test_create_returns_201_with_contract_fields(client: TestClient) -> None:
    body = _create(
        client,
        title="  Physics  ",
        description="notes",
        icon="T",
        defaultModel="gpt-4o",
    )
    assert set(body) == FIELDS
    assert body["title"] == "Physics"  # trimmed, like zod
    assert body["description"] == "notes"
    assert body["icon"] == "T"
    assert body["defaultModel"] == "gpt-4o"
    assert JS_ISO.match(body["createdAt"])
    assert JS_ISO.match(body["updatedAt"])


def test_create_with_title_only_uses_default_model(client: TestClient) -> None:
    body = _create(client)
    assert body["description"] is None
    assert body["icon"] is None
    assert body["defaultModel"] == "gpt-4o-mini"


def test_create_ignores_unknown_keys_and_user_id(client: TestClient) -> None:
    body = _create(client, userId="someone-else", extra=1)
    assert "userId" not in body

    async def owner(db: AsyncSession) -> str:
        ws = (await db.execute(select(Workspace).where(Workspace.id == body["id"]))).scalar_one()
        return ws.user_id

    assert run_db(client, owner) != "someone-else"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({}, "title"),
        ({"title": "   "}, "title"),
        ({"title": "x" * 121}, "title"),
        ({"title": None}, "title"),
        ({"title": "x", "description": "d" * 501}, "description"),
        ({"title": "x", "icon": "123456789"}, "icon"),
        ({"title": "x", "defaultModel": "bad"}, "defaultModel"),
        ({"title": "x", "defaultModel": None}, "defaultModel"),
    ],
)
def test_create_validation_errors(client: TestClient, body: dict[str, Any], field: str) -> None:
    r = client.post("/api/workspaces", json=body)
    assert r.status_code == 400
    data = r.json()
    assert data["error"] == "Validation failed"
    assert list(data["details"]) == [field]
    assert all(isinstance(m, str) for m in data["details"][field])


def test_create_limits_allow_max_lengths(client: TestClient) -> None:
    body = _create(client, title="x" * 120, description="d" * 500, icon="12345678")
    assert len(body["title"]) == 120


# --- get ----------------------------------------------------------------------


def test_get_own_workspace(client: TestClient) -> None:
    created = _create(client, title="mine")
    r = client.get(f"/api/workspaces/{created['id']}")
    assert r.status_code == 200
    assert r.json() == created


def test_get_missing_and_foreign_workspace_are_404(client: TestClient) -> None:
    foreign = _other_user_workspace(client)
    for ws_id in ("nonexistent", foreign):
        r = client.get(f"/api/workspaces/{ws_id}")
        assert r.status_code == 404
        assert r.json() == {"error": "Workspace not found"}


# --- update -------------------------------------------------------------------


def test_update_changes_only_sent_fields(client: TestClient) -> None:
    created = _create(client, title="t", description="old", icon="T")
    r = client.patch(f"/api/workspaces/{created['id']}", json={"description": "updated"})
    assert r.status_code == 200
    body = r.json()
    assert body["description"] == "updated"
    assert body["title"] == "t"
    assert body["icon"] == "T"
    assert body["createdAt"] == created["createdAt"]
    assert body["updatedAt"] >= created["updatedAt"]


def test_update_empty_body_matches_fixture(client: TestClient) -> None:
    created = _create(client)
    r = client.patch(f"/api/workspaces/{created['id']}", json={})
    assert r.status_code == 400
    assert r.json() == {"error": "Validation failed", "details": {}}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"title": ""}, "title"),
        ({"title": None}, "title"),
        ({"defaultModel": "bad"}, "defaultModel"),
    ],
)
def test_update_validation_errors(client: TestClient, body: dict[str, Any], field: str) -> None:
    created = _create(client)
    r = client.patch(f"/api/workspaces/{created['id']}", json=body)
    assert r.status_code == 400
    assert list(r.json()["details"]) == [field]


def test_update_missing_and_foreign_workspace_are_404(client: TestClient) -> None:
    foreign = _other_user_workspace(client)
    for ws_id in ("nonexistent", foreign):
        r = client.patch(f"/api/workspaces/{ws_id}", json={"title": "x"})
        assert r.status_code == 404
        assert r.json() == {"error": "Workspace not found"}

    async def title(db: AsyncSession) -> str:
        return (
            await db.execute(select(Workspace.title).where(Workspace.id == foreign))
        ).scalar_one()

    assert run_db(client, title) == "Bob's"


# --- delete -------------------------------------------------------------------


def test_delete_removes_row_and_pinecone_namespace(
    client: TestClient, pinecone: FakePinecone
) -> None:
    created = _create(client)
    r = client.delete(f"/api/workspaces/{created['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert pinecone.deleted == [(True, created["id"])]
    assert pinecone.index_names == [client.app.state.settings.pinecone_index]  # type: ignore[attr-defined]
    assert client.get(f"/api/workspaces/{created['id']}").status_code == 404


def test_delete_missing_and_foreign_workspace_are_404(
    client: TestClient, pinecone: FakePinecone
) -> None:
    foreign = _other_user_workspace(client)
    for ws_id in ("nonexistent", foreign):
        r = client.delete(f"/api/workspaces/{ws_id}")
        assert r.status_code == 404
        assert r.json() == {"error": "Workspace not found"}
    assert pinecone.deleted == []

    async def exists(db: AsyncSession) -> bool:
        return (await db.get(Workspace, foreign)) is not None

    assert run_db(client, exists)


def test_delete_when_namespace_does_not_exist_still_succeeds(
    client: TestClient, pinecone: FakePinecone
) -> None:
    pinecone.error = NotFoundException()
    created = _create(client)
    assert client.delete(f"/api/workspaces/{created['id']}").status_code == 204
    assert client.get(f"/api/workspaces/{created['id']}").status_code == 404


def test_delete_when_pinecone_fails_logs_and_still_deletes(
    client: TestClient, pinecone: FakePinecone, caplog: pytest.LogCaptureFixture
) -> None:
    pinecone.error = RuntimeError("pinecone down")
    created = _create(client)
    with caplog.at_level(logging.ERROR, logger="nexusmind.workspaces"):
        assert client.delete(f"/api/workspaces/{created['id']}").status_code == 204
    assert "Failed to delete Pinecone namespace" in caplog.text
    assert client.get(f"/api/workspaces/{created['id']}").status_code == 404


# --- dates --------------------------------------------------------------------


def test_to_js_iso_matches_js_date_format() -> None:
    from datetime import UTC, datetime

    assert to_js_iso(datetime(2026, 11, 18, 9, 7, 10, 258123, tzinfo=UTC)) == (
        "2026-11-18T09:07:10.258Z"
    )
    assert to_js_iso(datetime(2026, 11, 18, 9, 7, 10)) == "2026-11-18T09:07:10.000Z"


# --- contract (Phase 0 fixture) -------------------------------------------------


def _fixture() -> dict[str, dict[str, Any]]:
    return {e["name"]: e for e in json.loads(FIXTURE.read_text(encoding="utf-8"))}


def _shape(value: Any) -> Any:
    """Keys and value types only. Ids, dates and texts change per run."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shape(v) for v in value[:1]]
    return type(value).__name__


def test_contract_matches_fixture(client: TestClient) -> None:
    fx = _fixture()

    created = client.post("/api/workspaces", json=fx["create"]["request"]["body"])
    assert created.status_code == fx["create"]["response"]["status"]
    assert _shape(created.json()) == _shape(fx["create"]["response"]["body"])
    ws_id = created.json()["id"]

    updated = client.patch(f"/api/workspaces/{ws_id}", json=fx["update"]["request"]["body"])
    assert updated.status_code == fx["update"]["response"]["status"]
    expected = dict(fx["update"]["response"]["body"])
    for key in ("id", "createdAt", "updatedAt"):
        expected.pop(key)
    assert {k: v for k, v in updated.json().items() if k in expected} == expected

    got = client.get(f"/api/workspaces/{ws_id}")
    assert got.status_code == fx["get"]["response"]["status"]
    assert got.json() == updated.json()

    listed = client.get("/api/workspaces")
    fixture_item = fx["list (existing data)"]["response"]["body"][0]
    assert listed.status_code == fx["list (existing data)"]["response"]["status"]
    assert [set(w) for w in listed.json()] == [set(fixture_item)]

    deleted = client.delete(f"/api/workspaces/{ws_id}")
    assert deleted.status_code == fx["delete"]["response"]["status"]

    for name in ("get after delete", "get not found"):
        entry = fx[name]
        path = entry["request"]["path"].replace("6c5344ae-7b89-4dd8-ad71-51997a8c2317", ws_id)
        r = client.get(path)
        assert r.status_code == entry["response"]["status"]
        assert r.json() == entry["response"]["body"]

    for name in ("workspace patch not found", "workspace delete not found"):
        entry = fx[name]
        r = client.request(
            entry["request"]["method"], entry["request"]["path"], json=entry["request"]["body"]
        )
        assert r.status_code == entry["response"]["status"]
        assert r.json() == entry["response"]["body"]

    for name in ("create validation error", "create bad model"):
        entry = fx[name]
        r = client.post("/api/workspaces", json=entry["request"]["body"])
        assert r.status_code == entry["response"]["status"]
        assert r.json()["error"] == entry["response"]["body"]["error"]
        assert set(r.json()["details"]) == set(entry["response"]["body"]["details"])

    entry = fx["update empty body"]
    r = client.patch(f"/api/workspaces/{_create(client)['id']}", json=entry["request"]["body"])
    assert r.status_code == entry["response"]["status"]
    assert r.json() == entry["response"]["body"]
