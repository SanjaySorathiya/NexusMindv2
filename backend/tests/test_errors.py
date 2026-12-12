"""Error responses must match the old Express contract: `{ error, details? }`."""

from collections.abc import Iterator

import pytest
from fastapi import APIRouter, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from nexusmind.api.app import create_app
from nexusmind.core.config import Settings, TestSettings
from nexusmind.core.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    QuotaExceededError,
    UnauthorizedError,
)
from nexusmind.core.resources import AppResources


async def fake_resources(settings: Settings) -> AppResources:
    return AppResources()


class WorkspaceIn(BaseModel):
    title: str
    default_model: int = 1


def build_test_router() -> APIRouter:
    router = APIRouter(prefix="/_test")

    @router.get("/not-found")
    async def not_found() -> None:
        raise NotFoundError("Workspace not found")

    @router.get("/unauthorized")
    async def unauthorized() -> None:
        raise UnauthorizedError()

    @router.get("/conflict")
    async def conflict() -> None:
        raise ConflictError("Already exists")

    @router.get("/quota")
    async def quota() -> None:
        raise QuotaExceededError(usage=50001, limit=50000)

    @router.get("/custom")
    async def custom() -> None:
        raise AppError("Bad thing", status_code=418, details={"hint": "teapot"})

    @router.get("/http-exception")
    async def http_exception() -> None:
        raise HTTPException(status_code=403, detail="Forbidden")

    @router.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret boom: db password is hunter2")

    @router.post("/workspaces")
    async def create_workspace(body: WorkspaceIn) -> WorkspaceIn:
        return body

    @router.get("/items")
    async def items(limit: int) -> dict[str, int]:
        return {"limit": limit}

    return router


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(TestSettings(), resource_factory=fake_resources)
    app.include_router(build_test_router())
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def test_not_found_error(client: TestClient) -> None:
    r = client.get("/_test/not-found")
    assert r.status_code == 404
    assert r.json() == {"error": "Workspace not found"}


def test_unauthorized_error_has_default_message(client: TestClient) -> None:
    r = client.get("/_test/unauthorized")
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


def test_conflict_error(client: TestClient) -> None:
    r = client.get("/_test/conflict")
    assert r.status_code == 409
    assert r.json() == {"error": "Already exists"}


def test_quota_error_has_usage_and_limit(client: TestClient) -> None:
    r = client.get("/_test/quota")
    assert r.status_code == 402
    assert r.json() == {
        "error": "Token quota exceeded",
        "details": {"usage": 50001, "limit": 50000},
    }


def test_custom_app_error_keeps_status_and_details(client: TestClient) -> None:
    r = client.get("/_test/custom")
    assert r.status_code == 418
    assert r.json() == {"error": "Bad thing", "details": {"hint": "teapot"}}


def test_http_exception_uses_error_key(client: TestClient) -> None:
    r = client.get("/_test/http-exception")
    assert r.status_code == 403
    assert r.json() == {"error": "Forbidden"}


def test_unknown_route_uses_error_key(client: TestClient) -> None:
    r = client.get("/does-not-exist")
    assert r.status_code == 404
    assert r.json() == {"error": "Not Found"}


def test_validation_error_matches_zod_shape(client: TestClient) -> None:
    r = client.post("/_test/workspaces", json={"default_model": 1})
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "Validation failed"
    assert list(body["details"]) == ["title"]
    assert all(isinstance(m, str) for m in body["details"]["title"])


def test_validation_error_groups_messages_by_field(client: TestClient) -> None:
    r = client.post("/_test/workspaces", json={"default_model": "nope"})
    assert r.status_code == 400
    assert sorted(r.json()["details"]) == ["default_model", "title"]


def test_validation_error_for_query_param(client: TestClient) -> None:
    r = client.get("/_test/items", params={"limit": "abc"})
    assert r.status_code == 400
    assert list(r.json()["details"]) == ["limit"]


def test_validation_error_without_field_has_empty_details(client: TestClient) -> None:
    r = client.post(
        "/_test/workspaces",
        content="not json",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 400
    assert r.json() == {"error": "Validation failed", "details": {}}


def test_unhandled_error_is_hidden(client: TestClient) -> None:
    r = client.get("/_test/boom")
    assert r.status_code == 500
    assert r.json() == {"error": "Internal server error"}
    assert "hunter2" not in r.text
