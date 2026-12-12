import pytest
from pydantic import ValidationError

from nexusmind.core.config import (
    LocalSettings,
    ProductionSettings,
    TestSettings,
    get_settings,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.chdir("tests")  # no .env file is picked up from the project root
    for key in ("APP_ENV", "AUTH_SECRET", "DATABASE_URL", "OPENAI_API_KEY"):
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


def test_production_accepts_valid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_SECRET", "x" * 40)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("PINECONE_API_KEY", "pc-test")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db.example.com/nexusmind")
    assert isinstance(get_settings(), ProductionSettings)


def test_secrets_are_hidden_in_repr() -> None:
    assert "change-me" not in repr(get_settings())
