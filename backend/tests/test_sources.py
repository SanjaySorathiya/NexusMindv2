"""Source endpoints (task 4.1): CRUD, validation, quota, PDF upload, Kafka event, contract."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from pinecone import Pinecone
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth_helpers import ADA, auth_client, run_db, sign_in
from nexusmind.db.models import Source, SourceChunk, SourceStatus, SourceType, User, Workspace
from nexusmind.events import SOURCE_CREATED
from nexusmind.sources import storage
from nexusmind.sources.service import QUEUE_FAILED_MESSAGE
from nexusmind.vectorstore import VectorStore
from pdf_helpers import blank_pdf, text_pdf
from vector_fakes import FakePinecone

FIXTURE = Path(__file__).parent / "fixtures" / "contract" / "sources.json"
FIELDS = {
    "id",
    "workspaceId",
    "type",
    "title",
    "content",
    "url",
    "status",
    "metadata",
    "createdAt",
    "updatedAt",
}


class FakeProducer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.error: Exception | None = None

    async def send_and_wait(
        self, topic: str, value: bytes | None = None, key: bytes | None = None
    ) -> None:
        if self.error is not None:
            raise self.error
        assert value is not None and key is not None
        self.sent.append((topic, key.decode(), json.loads(value)))

    async def stop(self) -> None:  # called by AppResources.close()
        return None


class FakeStorage:
    def __init__(self) -> None:
        self.uploads: list[tuple[bytes, str]] = []
        self.deleted: list[tuple[str, str]] = []

    async def upload(self, settings: Any, data: bytes, filename: str) -> storage.StoredFile:
        self.uploads.append((data, filename))
        return storage.StoredFile(
            secure_url=f"https://res.cloudinary.com/demo/raw/upload/{filename}",
            public_id=f"nexusmind/pdfs/{filename}",
            bytes=len(data),
            original_filename=filename,
            resource_type="raw",
        )

    async def delete(self, settings: Any, public_id: str, resource_type: str = "raw") -> None:
        self.deleted.append((public_id, resource_type))


@pytest.fixture
def producer() -> FakeProducer:
    return FakeProducer()


@pytest.fixture
def files(monkeypatch: pytest.MonkeyPatch) -> FakeStorage:
    fake = FakeStorage()
    monkeypatch.setattr(storage, "upload_pdf", fake.upload)
    monkeypatch.setattr(storage, "delete_file", fake.delete)
    return fake


@pytest.fixture
def pinecone() -> FakePinecone:
    return FakePinecone()


@pytest.fixture
def client(
    producer: FakeProducer, files: FakeStorage, pinecone: FakePinecone
) -> Iterator[TestClient]:
    with auth_client(ADA) as c:
        app: Any = c.app
        app.state.resources.vectors = VectorStore(cast(Pinecone, pinecone), "test-index")
        app.state.resources.kafka_producer = producer
        app.state.settings = app.state.settings.model_copy(
            update={"firecrawl_api_key": SecretStr("fc-test")}
        )
        sign_in(c)
        yield c


@pytest.fixture
def ws(client: TestClient) -> str:
    r = client.post("/api/workspaces", json={"title": "Sources"})
    assert r.status_code == 201
    return str(r.json()["id"])


def _base(ws: str) -> str:
    return f"/api/workspaces/{ws}/sources"


def _text(client: TestClient, ws: str, **body: Any) -> dict[str, Any]:
    payload = {"type": "TEXT", "title": "Note", "content": "Route 53 is DNS.", **body}
    r = client.post(f"{_base(ws)}/text-markdown", json=payload)
    assert r.status_code == 201, r.text
    return dict(r.json())


def _set(client: TestClient, source_id: str, **values: Any) -> None:
    async def update(db: AsyncSession) -> None:
        source = await db.get(Source, source_id)
        assert source is not None
        for key, value in values.items():
            setattr(source, key, value)

    run_db(client, update)


def _set_usage(client: TestClient, usage: int) -> None:
    async def update(db: AsyncSession) -> None:
        user = (await db.execute(select(User).where(User.email == ADA["email"]))).scalar_one()
        user.token_usage = usage

    run_db(client, update)


def _count(client: TestClient, model: Any) -> int:
    async def count(db: AsyncSession) -> int:
        return int((await db.execute(select(func.count()).select_from(model))).scalar_one())

    return int(run_db(client, count))


def _pdf_upload(
    client: TestClient,
    ws: str,
    data: bytes,
    *,
    filename: str = "guide.pdf",
    content_type: str = "application/pdf",
    title: str | None = None,
) -> Any:
    form = {"title": title} if title is not None else None
    return client.post(
        f"{_base(ws)}/pdf", files={"file": (filename, data, content_type)}, data=form
    )


# --- auth and ownership ---------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("GET", ""),
        ("GET", "/s1"),
        ("POST", "/text-markdown"),
        ("POST", "/pdf"),
        ("POST", "/website"),
        ("POST", "/youtube"),
        ("POST", "/bulk-delete"),
        ("POST", "/s1/retry"),
        ("DELETE", "/s1"),
    ],
)
def test_every_route_needs_sign_in(method: str, suffix: str) -> None:
    with auth_client(ADA) as c:
        r = c.request(method, f"/api/workspaces/w1/sources{suffix}")
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized"}


def test_foreign_workspace_is_not_found(client: TestClient) -> None:
    async def create(db: AsyncSession) -> str:
        bob = User(name="Bob", email="bob@example.com", email_verified=True)
        db.add(bob)
        await db.flush()
        ws = Workspace(user_id=bob.id, title="Bob's")
        db.add(ws)
        await db.flush()
        return str(ws.id)

    other = run_db(client, create)
    for r in (
        client.get(_base(other)),
        client.post(
            f"{_base(other)}/text-markdown", json={"type": "TEXT", "title": "a", "content": "b"}
        ),
    ):
        assert r.status_code == 404
        assert r.json() == {"error": "Workspace not found"}


# --- list and get -----------------------------------------------------------------


def test_list_is_empty_then_newest_first(client: TestClient, ws: str) -> None:
    assert client.get(_base(ws)).json() == []
    first = _text(client, ws, title="first")
    time.sleep(0.02)  # Windows clock ticks about every 15 ms; keep the two times apart
    second = _text(client, ws, title="second")
    ids = [s["id"] for s in client.get(_base(ws)).json()]
    assert ids == [second["id"], first["id"]]


def test_list_filters(client: TestClient, ws: str) -> None:
    note = _text(client, ws, title="Route note", content="alpha")
    md = _text(client, ws, type="MARKDOWN", title="Other", content="# Has ROUTE inside")
    _text(client, ws, title="Unrelated", content="beta")
    _set(client, md["id"], status=SourceStatus.READY)

    def ids(query: str) -> set[str]:
        r = client.get(f"{_base(ws)}?{query}")
        assert r.status_code == 200, r.text
        return {s["id"] for s in r.json()}

    assert ids("type=MARKDOWN") == {md["id"]}
    assert ids("status=READY") == {md["id"]}
    assert ids("q=route") == {note["id"], md["id"]}  # title or content, any case
    assert ids("q=route&status=PENDING") == {note["id"]}
    assert ids("q=%25") == set()  # LIKE wildcards are escaped
    assert len(ids("q=++")) == 3  # blank after trim means no filter


def test_list_bad_filter(client: TestClient, ws: str) -> None:
    r = client.get(f"{_base(ws)}?type=BAD&status=NOPE")
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "Invalid query parameters"
    assert set(body["details"]) == {"type", "status"}


def test_get_source(client: TestClient, ws: str) -> None:
    created = _text(client, ws)
    r = client.get(f"{_base(ws)}/{created['id']}")
    assert r.status_code == 200
    assert r.json() == created


def test_get_missing_or_other_workspace_source(client: TestClient, ws: str) -> None:
    created = _text(client, ws)
    other_ws = client.post("/api/workspaces", json={"title": "Other"}).json()["id"]
    for path in (f"{_base(ws)}/nope", f"{_base(other_ws)}/{created['id']}"):
        r = client.get(path)
        assert r.status_code == 404
        assert r.json() == {"error": "Source not found"}


# --- text and markdown ----------------------------------------------------------------


def test_create_text_publishes_event(client: TestClient, ws: str, producer: FakeProducer) -> None:
    created = _text(client, ws, title="  Note  ", content="  body  ")
    assert set(created) == FIELDS
    assert created["workspaceId"] == ws
    assert (created["type"], created["title"], created["content"]) == ("TEXT", "Note", "body")
    assert (created["status"], created["url"], created["metadata"]) == ("PENDING", None, None)

    topic, key, event = producer.sent[-1]
    assert (topic, key) == (SOURCE_CREATED, created["id"])
    assert event["sourceId"] == created["id"]
    assert event["workspaceId"] == ws
    assert event["eventId"] and event["occurredAt"]


def test_create_markdown(client: TestClient, ws: str) -> None:
    created = _text(client, ws, type="MARKDOWN", content="# Heading")
    assert created["type"] == "MARKDOWN"


@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({"type": "TEXT"}, {"title", "content"}),
        ({"type": "TEXT", "title": "   ", "content": "x"}, {"title"}),
        ({"type": "TEXT", "title": "x" * 201, "content": "x"}, {"title"}),
        ({"type": "PDF", "title": "x", "content": "x"}, {"type"}),
        ({"type": "TEXT", "title": None, "content": "x"}, {"title"}),
    ],
)
def test_text_validation(
    client: TestClient, ws: str, body: dict[str, Any], fields: set[str]
) -> None:
    r = client.post(f"{_base(ws)}/text-markdown", json=body)
    assert r.status_code == 400
    assert r.json()["error"] == "Validation failed"
    assert set(r.json()["details"]) == fields


def test_kafka_failure_marks_source_failed(
    client: TestClient, ws: str, producer: FakeProducer
) -> None:
    producer.error = RuntimeError("broker down")
    created = _text(client, ws)
    assert created["status"] == "FAILED"
    assert created["metadata"] == {"processingError": QUEUE_FAILED_MESSAGE}


# --- quota ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("suffix", "body"),
    [
        ("/text-markdown", {"type": "TEXT", "title": "a", "content": "b"}),
        ("/website", {"url": "https://example.com"}),
        ("/youtube", {"url": "https://youtu.be/dQw4w9WgXcQ"}),
    ],
)
def test_quota_exceeded(client: TestClient, ws: str, suffix: str, body: dict[str, Any]) -> None:
    _set_usage(client, 50_000)
    r = client.post(f"{_base(ws)}{suffix}", json=body)
    assert r.status_code == 402
    assert r.json() == {
        "error": "Token quota exceeded",
        "details": {"usage": 50_000, "limit": 50_000},
    }
    assert _count(client, Source) == 0


def test_quota_exceeded_on_pdf_and_retry(client: TestClient, ws: str, files: FakeStorage) -> None:
    created = _text(client, ws)
    _set(client, created["id"], status=SourceStatus.FAILED)
    _set_usage(client, 60_000)
    assert _pdf_upload(client, ws, text_pdf("hi")).status_code == 402
    assert client.post(f"{_base(ws)}/{created['id']}/retry").status_code == 402
    assert files.uploads == []


# --- website and youtube -------------------------------------------------------------------


def test_website_import_is_queued(client: TestClient, ws: str, producer: FakeProducer) -> None:
    r = client.post(f"{_base(ws)}/website", json={"url": " https://example.com/docs "})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["type"] == "WEBSITE"
    assert body["title"] == "https://example.com/docs"
    assert body["url"] == "https://example.com/docs"
    assert body["content"] is None
    assert body["metadata"] == {"importedFrom": "https://example.com/docs", "autoTitle": True}
    assert producer.sent[-1][1] == body["id"]


def test_website_import_keeps_given_title(client: TestClient, ws: str) -> None:
    r = client.post(f"{_base(ws)}/website", json={"url": "https://example.com", "title": "Docs"})
    assert r.json()["title"] == "Docs"
    assert r.json()["metadata"]["autoTitle"] is False


@pytest.mark.parametrize(
    "url",
    ["not a url", "ftp://example.com", "javascript:alert(1)", "https://", "file:///etc/passwd"],
)
def test_website_url_validation(client: TestClient, ws: str, url: str) -> None:
    r = client.post(f"{_base(ws)}/website", json={"url": url})
    assert r.status_code == 400
    assert r.json() == {
        "error": "Validation failed",
        "details": {"url": ["Value error, Enter a valid URL"]},
    }


def test_website_needs_firecrawl_key(client: TestClient, ws: str) -> None:
    app: Any = client.app
    app.state.settings = app.state.settings.model_copy(update={"firecrawl_api_key": SecretStr("")})
    r = client.post(f"{_base(ws)}/website", json={"url": "https://example.com"})
    assert r.status_code == 400
    assert r.json() == {"error": "Firecrawl is not configured on the server"}


@pytest.mark.parametrize(
    ("url", "video_id"),
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?t=10", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/4vCxFEpG-k0", "4vCxFEpG-k0"),
    ],
)
def test_youtube_import_is_queued(client: TestClient, ws: str, url: str, video_id: str) -> None:
    r = client.post(f"{_base(ws)}/youtube", json={"url": url})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["type"], body["url"], body["content"]) == ("YOUTUBE", url, None)
    assert body["title"] == f"YouTube: {video_id}"
    assert body["metadata"] == {"videoId": video_id}


def test_youtube_bad_url(client: TestClient, ws: str) -> None:
    r = client.post(f"{_base(ws)}/youtube", json={"url": "https://vimeo.com/123"})
    assert r.status_code == 400
    assert r.json() == {"error": "Enter a valid YouTube URL"}


def test_youtube_missing_url(client: TestClient, ws: str) -> None:
    r = client.post(f"{_base(ws)}/youtube", json={})
    assert r.status_code == 400
    assert set(r.json()["details"]) == {"url"}


# --- pdf -----------------------------------------------------------------------------------


def test_pdf_upload(
    client: TestClient, ws: str, files: FakeStorage, producer: FakeProducer
) -> None:
    data = text_pdf("Route 53 is DNS.", "Second page.")
    r = _pdf_upload(client, ws, data, filename="Guide.PDF")
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["type"], body["title"], body["status"]) == ("PDF", "Guide", "PENDING")
    assert body["content"] == "Route 53 is DNS.\n\nSecond page."
    assert body["metadata"] == {
        "fileUrl": "https://res.cloudinary.com/demo/raw/upload/Guide.PDF",
        "fileName": "Guide.PDF",
        "fileSize": len(data),
        "publicId": "nexusmind/pdfs/Guide.PDF",
        "resourceType": "raw",
        "pageCount": 2,
        "pages": ["Route 53 is DNS.", "Second page."],
    }
    assert files.uploads == [(data, "Guide.PDF")]
    assert producer.sent[-1][1] == body["id"]


def test_pdf_upload_with_title(client: TestClient, ws: str) -> None:
    r = _pdf_upload(client, ws, text_pdf("x"), title="  My title ")
    assert r.json()["title"] == "My title"


def test_pdf_missing_file(client: TestClient, ws: str) -> None:
    for r in (
        client.post(f"{_base(ws)}/pdf"),
        client.post(f"{_base(ws)}/pdf", data={"title": "x"}),
    ):
        assert r.status_code == 400
        assert r.json() == {"error": "PDF file is required"}


@pytest.mark.parametrize(
    ("data", "content_type"),
    [(b"hello", "text/plain"), (b"not a pdf at all", "application/pdf")],
)
def test_pdf_wrong_type(
    client: TestClient, ws: str, files: FakeStorage, data: bytes, content_type: str
) -> None:
    r = _pdf_upload(client, ws, data, content_type=content_type)
    assert r.status_code == 400
    assert r.json() == {"error": "Only PDF files are allowed"}
    assert files.uploads == []


def test_pdf_too_large(client: TestClient, ws: str, files: FakeStorage) -> None:
    data = b"%PDF-1.4\n" + b"0" * (4 * 1024 * 1024)
    r = _pdf_upload(client, ws, data)
    assert r.status_code == 400
    assert r.json() == {"error": "File too large"}
    assert files.uploads == []


def test_scanned_pdf_never_reaches_storage(client: TestClient, ws: str, files: FakeStorage) -> None:
    r = _pdf_upload(client, ws, blank_pdf())
    assert r.status_code == 400
    assert r.json() == {"error": "Scanned PDF not supported, please try with Normal text PDF"}
    assert files.uploads == []
    assert _count(client, Source) == 0


def test_pdf_title_too_long(client: TestClient, ws: str) -> None:
    r = _pdf_upload(client, ws, text_pdf("x"), title="t" * 201)
    assert r.status_code == 400
    assert set(r.json()["details"]) == {"title"}


# --- retry ---------------------------------------------------------------------------------


def _add_chunk(client: TestClient, source_id: str) -> None:
    async def add(db: AsyncSession) -> None:
        db.add(SourceChunk(source_id=source_id, index=0, content="old", token_count=1))

    run_db(client, add)


def test_retry_failed_source(client: TestClient, ws: str, producer: FakeProducer) -> None:
    created = _text(client, ws)
    _add_chunk(client, created["id"])
    _set(
        client,
        created["id"],
        status=SourceStatus.FAILED,
        meta={"processingError": "boom", "videoId": "keep"},
    )
    sent_before = len(producer.sent)

    r = client.post(f"{_base(ws)}/{created['id']}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "PENDING"
    assert r.json()["metadata"] == {"videoId": "keep"}
    assert _count(client, SourceChunk) == 0
    assert len(producer.sent) == sent_before + 1


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (SourceStatus.READY, "Source is already processed and ready"),
        (SourceStatus.PROCESSING, "Source is already being processed"),
    ],
)
def test_retry_refused(client: TestClient, ws: str, status: SourceStatus, message: str) -> None:
    created = _text(client, ws)
    _set(client, created["id"], status=status)
    r = client.post(f"{_base(ws)}/{created['id']}/retry")
    assert r.status_code == 400
    assert r.json() == {"error": message}


def test_retry_missing_source(client: TestClient, ws: str) -> None:
    r = client.post(f"{_base(ws)}/nope/retry", json={})
    assert r.status_code == 404
    assert r.json() == {"error": "Source not found"}


# --- delete --------------------------------------------------------------------------------


def test_delete_source_and_chunks(client: TestClient, ws: str) -> None:
    created = _text(client, ws)
    _add_chunk(client, created["id"])
    r = client.delete(f"{_base(ws)}/{created['id']}")
    assert r.status_code == 204
    assert r.content == b""
    assert _count(client, Source) == 0
    assert _count(client, SourceChunk) == 0
    assert client.delete(f"{_base(ws)}/{created['id']}").json() == {"error": "Source not found"}


def test_delete_pdf_removes_stored_file(client: TestClient, ws: str, files: FakeStorage) -> None:
    created = _pdf_upload(client, ws, text_pdf("x"), filename="a.pdf").json()
    assert client.delete(f"{_base(ws)}/{created['id']}").status_code == 204
    assert files.deleted == [("nexusmind/pdfs/a.pdf", "raw")]


def test_bulk_delete(client: TestClient, ws: str, files: FakeStorage) -> None:
    a = _text(client, ws)
    b = _pdf_upload(client, ws, text_pdf("x"), filename="b.pdf").json()
    keep = _text(client, ws)
    r = client.post(f"{_base(ws)}/bulk-delete", json={"sourceIds": [a["id"], b["id"], a["id"]]})
    assert r.status_code == 204
    assert [s["id"] for s in client.get(_base(ws)).json()] == [keep["id"]]
    assert files.deleted == [("nexusmind/pdfs/b.pdf", "raw")]


def test_bulk_delete_is_all_or_nothing(client: TestClient, ws: str) -> None:
    a = _text(client, ws)
    r = client.post(f"{_base(ws)}/bulk-delete", json={"sourceIds": [a["id"], "missing"]})
    assert r.status_code == 404
    assert r.json() == {"error": "Source not found"}
    assert _count(client, Source) == 1


def _add_vectors(pinecone: FakePinecone, ws: str, *source_ids: str) -> None:
    """Put two chunks of each source in the workspace namespace."""
    rows = pinecone.fake_index.namespaces.setdefault(ws, {})
    for source_id in source_ids:
        for i in range(2):
            rows[f"{source_id}#{i}"] = {"_id": f"{source_id}#{i}", "source_id": source_id}


def test_delete_source_removes_its_vectors(
    client: TestClient, ws: str, pinecone: FakePinecone
) -> None:
    """Old server bug 16: chat could still quote a deleted source."""
    gone, keep = _text(client, ws)["id"], _text(client, ws)["id"]
    _add_vectors(pinecone, ws, gone, keep)
    assert client.delete(f"{_base(ws)}/{gone}").status_code == 204
    assert pinecone.fake_index.source_ids(ws) == {keep}


def test_bulk_delete_removes_vectors(client: TestClient, ws: str, pinecone: FakePinecone) -> None:
    a, b, keep = (_text(client, ws)["id"] for _ in range(3))
    _add_vectors(pinecone, ws, a, b, keep)
    r = client.post(f"{_base(ws)}/bulk-delete", json={"sourceIds": [a, b]})
    assert r.status_code == 204
    assert pinecone.fake_index.source_ids(ws) == {keep}


def test_refused_bulk_delete_keeps_vectors(
    client: TestClient, ws: str, pinecone: FakePinecone
) -> None:
    a = _text(client, ws)["id"]
    _add_vectors(pinecone, ws, a)
    client.post(f"{_base(ws)}/bulk-delete", json={"sourceIds": [a, "missing"]})
    assert pinecone.fake_index.source_ids(ws) == {a}


def test_delete_source_when_pinecone_fails_still_succeeds(
    client: TestClient, ws: str, pinecone: FakePinecone, caplog: pytest.LogCaptureFixture
) -> None:
    created = _text(client, ws)
    pinecone.fake_index.error = RuntimeError("pinecone down")
    assert client.delete(f"{_base(ws)}/{created['id']}").status_code == 204
    assert _count(client, Source) == 0
    assert "Failed to delete vectors" in caplog.text


def test_retry_clears_the_content_hash(client: TestClient, ws: str) -> None:
    """Retry deletes the chunk rows, so the worker must not skip the source as unchanged."""
    created = _text(client, ws)
    _set(client, created["id"], status=SourceStatus.FAILED, meta={"contentHash": "x", "a": 1})
    r = client.post(f"{_base(ws)}/{created['id']}/retry")
    assert r.json()["metadata"] == {"a": 1}


def test_bulk_delete_validation(client: TestClient, ws: str) -> None:
    r = client.post(f"{_base(ws)}/bulk-delete", json={"sourceIds": []})
    assert r.status_code == 400
    assert r.json()["error"] == "Validation failed"
    assert set(r.json()["details"]) == {"sourceIds"}


# --- contract (Phase 0 fixtures) ---------------------------------------------------------------


def _fixture(name: str) -> dict[str, Any]:
    entries = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return dict(next(e for e in entries if e["name"] == name))


def test_contract_source_shape(client: TestClient, ws: str) -> None:
    expected = _fixture("create text")["response"]
    created = _text(client, ws, **{k: expected["body"][k] for k in ("type", "title", "content")})
    assert set(created) == set(expected["body"]) == FIELDS
    for key in ("type", "title", "content", "url", "status", "metadata"):
        assert created[key] == expected["body"][key]


@pytest.mark.parametrize(
    "name",
    [
        "retry on ready source",
        "get not found",
        "delete not found",
        "retry not found",
        "pdf missing file",
    ],
)
def test_contract_error_bodies(client: TestClient, ws: str, name: str) -> None:
    entry = _fixture(name)
    created = _text(client, ws)
    _set(client, created["id"], status=SourceStatus.READY)
    method = entry["request"]["method"]
    suffix = entry["request"]["path"].split("/sources", 1)[1]
    suffix = suffix.replace("cmx9a15eb0000s8ihp39nlmtd", created["id"])
    r = client.request(method, f"{_base(ws)}{suffix}")
    assert r.status_code == entry["response"]["status"]
    assert r.json() == entry["response"]["body"]


@pytest.mark.parametrize(
    "name",
    [
        "list bad type filter",
        "text validation error",
        "website validation error",
        "bulk delete validation error",
    ],
)
def test_contract_validation_shapes(client: TestClient, ws: str, name: str) -> None:
    """Same status, error text and fields. Message wording is Pydantic's (Phase 3 decision)."""
    entry = _fixture(name)
    path = entry["request"]["path"].split("/sources", 1)[1]
    r = client.request(
        entry["request"]["method"], f"{_base(ws)}{path}", json=entry["request"]["body"]
    )
    expected = entry["response"]
    assert r.status_code == expected["status"]
    assert r.json()["error"] == expected["body"]["error"]
    assert set(r.json()["details"]) == set(expected["body"]["details"])


def test_type_enum_includes_drive_but_routes_do_not(client: TestClient, ws: str) -> None:
    """GOOGLE_DRIVE is in the database enum, but not accepted as a list filter yet (Phase 11)."""
    assert SourceType.GOOGLE_DRIVE.value == "GOOGLE_DRIVE"
    assert client.get(f"{_base(ws)}?type=GOOGLE_DRIVE").status_code == 400
