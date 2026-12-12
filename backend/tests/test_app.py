import pytest
from fastapi.testclient import TestClient

from nexusmind.api.app import create_app
from nexusmind.core.config import Settings, TestSettings
from nexusmind.core.resources import AppResources


async def fake_resources(settings: Settings) -> AppResources:
    return AppResources()


@pytest.fixture
def client() -> TestClient:
    app = create_app(TestSettings(), resource_factory=fake_resources)
    with TestClient(app) as c:
        yield c


def test_root_matches_contract(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert r.json() == {"message": "Hello"}


def test_health_matches_contract(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_request_id_is_created(client: TestClient) -> None:
    assert len(client.get("/health").headers["x-request-id"]) == 32


def test_request_id_is_kept_when_safe(client: TestClient) -> None:
    r = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"


def test_request_id_replaced_when_unsafe(client: TestClient) -> None:
    r = client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert r.headers["x-request-id"] != "bad id\twith spaces"


def test_cors_allows_client_with_credentials(client: TestClient) -> None:
    origin = TestSettings().client_url
    r = client.get("/health", headers={"Origin": origin})
    assert r.headers["access-control-allow-origin"] == origin
    assert r.headers["access-control-allow-credentials"] == "true"
    assert "X-Conversation-Id" in r.headers["access-control-expose-headers"]


def test_cors_blocks_other_origin(client: TestClient) -> None:
    r = client.get("/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_gzip_for_large_response(client: TestClient) -> None:
    app = client.app
    big = "x" * 5000

    @app.get("/_big")
    async def _big() -> dict[str, str]:
        return {"v": big}

    r = client.get("/_big", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip"


def test_lifespan_closes_resources() -> None:
    closed: list[bool] = []

    class Spy(AppResources):
        async def close(self) -> None:
            closed.append(True)

    async def factory(settings: Settings) -> AppResources:
        return Spy()

    with TestClient(create_app(TestSettings(), resource_factory=factory)):
        assert closed == []
    assert closed == [True]


def test_missing_keys_fail_startup() -> None:
    settings = TestSettings(openai_api_key="", pinecone_api_key="")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        settings.require_service_keys()
