import pytest
from pydantic import ValidationError

from nexusmind.core.config import (
    LocalSettings,
    ProductionSettings,
    Settings,
    TestSettings,
    get_settings,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.chdir("tests")  # no .env file is picked up from the project root
    for key in (
        "APP_ENV",
        "AUTH_SECRET",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "AUTH_URL",
        "CLIENT_URL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_default_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    assert isinstance(settings, LocalSettings)
    assert settings.port == 8080


def test_test_env_uses_test_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    settings = get_settings()
    assert isinstance(settings, TestSettings)
    assert settings.database_url.endswith("nexusmind_test")


def test_env_var_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", "9000")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", '["a","b"]')
    settings = get_settings()
    assert settings.port == 9000
    assert settings.llm_fallback_models == ["a", "b"]


def test_production_rejects_unsafe_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ValidationError) as exc:
        get_settings()
    assert "AUTH_SECRET" in str(exc.value)


def test_default_pinecone_index_is_not_the_v1_index() -> None:
    """The old app owns the index `nexusmind`. v2 must never write to it by default."""
    assert Settings.model_fields["pinecone_index"].default == "nexusmindv2"
    assert LocalSettings.model_fields["pinecone_index"].default == "nmv2local"


def _valid_production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_SECRET", "x" * 40)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("PINECONE_API_KEY", "pc-test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db.example.com/nexusmind")
    monkeypatch.setenv("AUTH_URL", "https://api.example.com")
    monkeypatch.setenv("CLIENT_URL", "https://app.example.com")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("AUTH_URL", "http://localhost:8081"),
        ("CLIENT_URL", "http://localhost:3001"),
        ("AUTH_URL", "http://127.0.0.1:8081"),
        ("CLIENT_URL", "http://app.example.com"),
    ],
)
def test_production_rejects_local_or_plain_http_urls(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    _valid_production_env(monkeypatch)
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError) as exc:
        get_settings()
    assert key in str(exc.value)


def test_production_accepts_https_public_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    _valid_production_env(monkeypatch)
    assert isinstance(get_settings(), ProductionSettings)


def test_secrets_are_hidden_in_repr() -> None:
    assert "change-me" not in repr(get_settings())
