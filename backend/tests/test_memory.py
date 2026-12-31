"""Memory endpoints and the Mem0 client. Mem0 is an in-memory fake transport, no network."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from auth_helpers import ADA, auth_client, sign_in
from nexusmind.memory import MemoryServiceError, MemoryStore

FIXTURE = Path(__file__).parent / "fixtures" / "contract" / "memory.json"
NOT_FOUND = {"error": "Memory not found"}
TIME = "2026-12-29T01:51:46.675940-08:00"
UNAVAILABLE = {"error": "The memory service is not available. Please retry."}


class FakeMem0:
    """Answers like the live API did on 2026-12-29."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []

    def put(self, user_id: str, text: str, **metadata: Any) -> str:
        memory_id = str(uuid.uuid4())
        self.rows[memory_id] = {
            "id": memory_id,
            "memory": text,
            "user_id": user_id,
            "metadata": metadata or None,
            "categories": None,
            "created_at": TIME,
            "updated_at": TIME,
        }
        return memory_id

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        if path == "/v3/memories/add/":
            text = body["messages"][0]["content"]
            memory_id = self.put(body["user_id"], text, **body["metadata"])
            result = {"id": memory_id, "data": {"memory": text}, "event": "ADD"}
            return httpx.Response(200, json={"status": "SUCCEEDED", "results": [result]})
        if path in ("/v3/memories/", "/v3/memories/search/"):
            user_id = body["filters"]["user_id"]
            rows = [r for r in self.rows.values() if r["user_id"] == user_id]
            return httpx.Response(200, json={"results": rows})
        memory_id = path.split("/")[3]
        if memory_id not in self.rows:
            return httpx.Response(404, json={"error": "Memory not found!"})
        if request.method == "DELETE":
            del self.rows[memory_id]
            return httpx.Response(200, json={"message": "Memory deleted successfully!"})
        if request.method == "PUT":
            self.rows[memory_id]["memory"] = body["text"]
        return httpx.Response(200, json=self.rows[memory_id])


def _store(handler: Callable[[httpx.Request], httpx.Response]) -> MemoryStore:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return MemoryStore(http, api_key="mem0-secret", timeout=5)


@pytest.fixture
def mem0() -> FakeMem0:
    return FakeMem0()


@pytest.fixture
def client(mem0: FakeMem0) -> Iterator[TestClient]:
    with auth_client(ADA) as c:
        c.app.state.resources.memory = _store(mem0)  # type: ignore[attr-defined]
        sign_in(c)
        yield c


@pytest.fixture
def user_id(client: TestClient) -> str:
    return str(client.get("/api/auth/get-session").json()["user"]["id"])


def _fixture(name: str) -> dict[str, Any]:
    entries = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return dict(next(e["response"] for e in entries if e["name"] == name))


ROUTES = [
    ("GET", ""),
    ("GET", "/search?q=x"),
    ("POST", ""),
    ("GET", "/x"),
    ("PATCH", "/x"),
    ("DELETE", "/x"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_every_route_needs_sign_in(method: str, path: str) -> None:
    with auth_client(ADA) as c:
        r = c.request(method, f"/api/memories{path}", json={"memory": "x"})
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


def test_full_life_of_a_memory(client: TestClient, mem0: FakeMem0, user_id: str) -> None:
    r = client.post("/api/memories", json={"memory": "  likes tea  ", "metadata": {"tag": "a"}})
    assert r.status_code == 201
    created = r.json()
    assert created["memory"] == "likes tea"
    assert created["source"] == "manual"
    assert created["metadata"] == {"tag": "a", "source": "manual"}
    sent = json.loads(mem0.requests[0].content)
    assert (sent["user_id"], sent["infer"]) == (user_id, False)
    assert mem0.requests[0].headers["authorization"] == "Token mem0-secret"

    path = f"/api/memories/{created['id']}"
    assert client.get(path).json()["memory"] == "likes tea"
    r = client.patch(path, json={"memory": "likes coffee"})
    assert (r.status_code, r.json()["memory"]) == (200, "likes coffee")
    assert [m["memory"] for m in client.get("/api/memories").json()] == ["likes coffee"]

    r = client.delete(path)
    assert (r.status_code, r.content) == (204, b"")
    for again in (client.get(path), client.delete(path), client.patch(path, json={"memory": "x"})):
        assert (again.status_code, again.json()) == (404, NOT_FOUND)


def test_the_client_cannot_mark_its_own_note_as_learned(client: TestClient) -> None:
    r = client.post("/api/memories", json={"memory": "x", "metadata": {"source": "learned"}})
    assert r.json()["source"] == "manual"


def test_shapes_match_the_contract(client: TestClient, mem0: FakeMem0, user_id: str) -> None:
    memory_id = mem0.put(user_id, "a", source="learned", workspaceId="w")
    created = client.post("/api/memories", json={"memory": "b"}).json()
    keys = set(_fixture("get by id")["body"])
    for body in (
        created,
        client.get(f"/api/memories/{memory_id}").json(),
        client.get("/api/memories").json()[0],
        client.get("/api/memories/search?q=a").json()[0],
    ):
        assert set(body) == keys == set(_fixture("list")["body"][0])
        assert body["categories"] == []
    assert client.get(f"/api/memories/{memory_id}").json()["source"] == "learned"


def test_search_sends_the_trimmed_query(client: TestClient, mem0: FakeMem0, user_id: str) -> None:
    mem0.put(user_id, "a")
    assert len(client.get("/api/memories/search", params={"q": " tea "}).json()) == 1
    assert json.loads(mem0.requests[-1].content) == {
        "query": "tea",
        "filters": {"user_id": user_id},
        "top_k": 8,
        "threshold": 0.1,
    }


def test_another_users_memory_is_not_found_and_not_changed(
    client: TestClient, mem0: FakeMem0
) -> None:
    memory_id = mem0.put("bob", "private")
    path = f"/api/memories/{memory_id}"
    for r in (client.get(path), client.patch(path, json={"memory": "x"}), client.delete(path)):
        assert (r.status_code, r.json()) == (404, NOT_FOUND)
    assert mem0.rows[memory_id]["memory"] == "private"
    assert {request.method for request in mem0.requests} == {"GET"}


def test_an_id_that_is_not_a_uuid_never_reaches_mem0(client: TestClient, mem0: FakeMem0) -> None:
    for bad in ("nope", "%2E%2E", "a%3Fb"):
        r = client.get(f"/api/memories/{bad}")
        assert r.status_code == 404
    assert mem0.requests == []


@pytest.mark.parametrize(
    ("method", "path", "body", "field"),
    [
        ("GET", "/search", None, "q"),
        ("GET", "/search?q=%20", None, "q"),
        ("POST", "", {}, "memory"),
        ("POST", "", {"memory": "  "}, "memory"),
        ("POST", "", {"memory": "x" * 2001}, "memory"),
        ("POST", "", {"memory": "x", "metadata": "no"}, "metadata"),
        ("PATCH", "/x", {}, "memory"),
    ],
)
def test_bad_input_is_a_400(
    client: TestClient, method: str, path: str, body: Any, field: str
) -> None:
    r = client.request(method, f"/api/memories{path}", json=body)
    assert r.status_code == 400
    assert r.json()["error"] == "Validation failed"
    assert list(r.json()["details"]) == [field]


def test_without_a_key_memory_is_off(client: TestClient) -> None:
    client.app.state.resources.memory = None  # type: ignore[attr-defined]
    path = f"/api/memories/{uuid.uuid4()}"
    assert client.get("/api/memories").json() == []
    assert client.get("/api/memories/search?q=x").json() == []
    assert client.get(path).status_code == 404
    assert client.patch(path, json={"memory": "x"}).status_code == 404
    assert client.delete(path).status_code == 404
    r = client.post("/api/memories", json={"memory": "x"})
    assert (r.status_code, r.json()) == (503, {"error": "Memory is not configured"})


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


BROKEN = {
    "rate limit": lambda _: httpx.Response(429, json={"error": "private text"}),
    "not json": lambda _: httpx.Response(200, text="private text"),
    "wrong shape": lambda _: httpx.Response(200, json={"detail": "private text"}),
    "not an object": lambda _: httpx.Response(200, json=["private text"]),
    "timeout": _timeout,
}


@pytest.mark.parametrize("handler", BROKEN.values(), ids=BROKEN.keys())
async def test_every_failure_is_a_safe_error(
    handler: Callable[[httpx.Request], httpx.Response], caplog: pytest.LogCaptureFixture
) -> None:
    store = _store(handler)
    with caplog.at_level(logging.DEBUG, logger="nexusmind"):
        for call in (store.list_all("u"), store.search("u", "q"), store.create("u", "mine", {})):
            with pytest.raises(MemoryServiceError):
                await call
    assert caplog.text
    assert "private text" not in caplog.text
    assert "mine" not in caplog.text
    assert "mem0-secret" not in caplog.text


def test_a_mem0_failure_is_a_502(client: TestClient) -> None:
    client.app.state.resources.memory = _store(_timeout)  # type: ignore[attr-defined]
    r = client.get("/api/memories")
    assert (r.status_code, r.json()) == (502, UNAVAILABLE)


@pytest.mark.parametrize("name", ["rate limit", "not json", "not an object", "timeout"])
async def test_a_broken_answer_for_one_memory_is_a_safe_error(name: str) -> None:
    with pytest.raises(MemoryServiceError):
        await _store(BROKEN[name]).get("u", str(uuid.uuid4()))


# --- memory in the chat ---------------------------------------------------------


async def test_chat_gets_this_workspace_and_manual_notes_only(mem0: FakeMem0) -> None:
    mem0.put("u", "learned here", source="learned", workspaceId="w1")
    mem0.put("u", "learned elsewhere", source="learned", workspaceId="w2")
    mem0.put("u", "learned without a tag", source="learned")
    mem0.put("u", "no metadata")
    mem0.put("u", "my note", source="manual")
    mem0.put("bob", "bob's note", source="manual")
    found = await _store(mem0).for_chat("u", "w1", "question")
    assert [m.memory for m in found] == ["learned here", "my note"]


async def test_chat_gets_at_most_eight_and_a_long_question_is_cut(mem0: FakeMem0) -> None:
    for number in range(16):
        mem0.put("u", f"note {number}", source="manual")
    assert len(await _store(mem0).for_chat("u", "w1", "x" * 9000)) == 8
    sent = json.loads(mem0.requests[0].content)
    assert (len(sent["query"]), sent["top_k"]) == (4000, 16)


async def test_an_empty_question_makes_no_call(mem0: FakeMem0) -> None:
    assert await _store(mem0).for_chat("u", "w1", "  ") == []
    assert mem0.requests == []


async def test_learned_memories_are_tagged_with_the_workspace(mem0: FakeMem0) -> None:
    await _store(mem0).learn(
        "u", workspace_id="w1", conversation_id="c1", question="hi", answer="hello"
    )
    body = json.loads(mem0.requests[0].content)
    assert body["metadata"] == {"source": "learned", "workspaceId": "w1", "conversationId": "c1"}
    assert (body["user_id"], body["infer"]) == ("u", True)
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]


@pytest.mark.parametrize("name", ["rate limit", "not json", "timeout"])
async def test_a_mem0_failure_never_breaks_the_chat(name: str) -> None:
    store = _store(BROKEN[name])
    assert await store.for_chat("u", "w1", "q") == []
    await store.learn("u", workspace_id="w1", conversation_id="c1", question="q", answer="a")


async def test_a_slow_mem0_does_not_hold_up_the_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(60)
        return httpx.Response(200, json={"results": []})

    monkeypatch.setattr("nexusmind.memory.client.CHAT_TIMEOUT_SECONDS", 0.02)
    http = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    assert await MemoryStore(http, api_key="k", timeout=5).for_chat("u", "w1", "q") == []
