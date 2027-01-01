"""Application settings. One class for all env vars, with a variant per environment.

Pick the environment with `APP_ENV` (`local`, `test`, `production`).
Use `get_settings()` everywhere. Do not read `os.environ` directly.
"""

import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from nexusmind.core.chat_models import CHAT_MODELS

AppEnv = Literal["local", "test", "production"]

_INSECURE_SECRET = "change-me-in-production"  # noqa: S105
_LOCAL_HOSTS = {None, "localhost", "127.0.0.1", "::1", "0.0.0.0"}  # noqa: S104


class Settings(BaseSettings):
    """Base settings. Every env var the backend reads is declared here."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- App ---
    app_env: AppEnv = "local"
    # Use 0.0.0.0 inside Docker so the port is reachable from outside the container.
    host: str = "127.0.0.1"
    port: int = 8080
    log_level: str = "INFO"
    client_url: str = "http://localhost:3001"

    # --- Database ---
    database_url: str = "postgresql+asyncpg://nexusmind:nexusmind@localhost:5432/nexusmind"

    # --- Auth and session ---
    auth_secret: SecretStr = SecretStr(_INSECURE_SECRET)
    auth_url: str = "http://localhost:8080"
    session_ttl_seconds: int = 60 * 60 * 24 * 7
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")

    # --- LLM gateway (LiteLLM Router, in-process) ---
    llm_primary_model: str = "gpt-4o-mini"
    llm_fallback_models: list[str] = Field(default_factory=lambda: ["anthropic/claude-haiku-5-5"])
    # Models a workspace can pick. They use the same fallbacks.
    llm_chat_models: list[str] = Field(default_factory=lambda: list[str](CHAT_MODELS))
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")

    moderation_timeout_seconds: float = 5.0

    # --- Embeddings and retrieval ---
    embedding_provider: Literal["openai", "jina"] = "openai"
    embedding_model: str = "text-embedding-3-small"
    embedding_dimension: int = 1536
    jina_api_key: SecretStr = SecretStr("")
    pinecone_api_key: SecretStr = SecretStr("")
    pinecone_index: str = "nexusmindv2"
    # Chat: passages found by the search, passages kept for the answer (about 600 tokens each,
    # charged to the user quota), and the reranker score below which a passage is unrelated.
    rag_top_k: int = 20
    rag_top_n: int = 5
    rerank_model: str = "jina-reranker-v3.5"
    rerank_min_score: float = 0.0
    rerank_timeout_seconds: float = 10.0

    # --- Redis ---
    redis_url: str = "redis://localhost:6379/0"
    cache_version: str = "v1"
    cache_default_ttl_seconds: int = 3600

    # --- Kafka ---
    kafka_bootstrap_servers: str = "localhost:9092"
    kafka_security_protocol: Literal["PLAINTEXT", "SSL"] = "PLAINTEXT"
    kafka_ssl_cafile: str = ""
    kafka_ssl_certfile: str = ""
    kafka_ssl_keyfile: str = ""
    kafka_consumer_group: str = "nexusmind-worker"
    # Used by the topic setup. Partitions limit how many jobs run at once, over all workers.
    kafka_topic_partitions: int = 3
    kafka_replication_factor: int = 1

    # --- Third-party services ---
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: SecretStr = SecretStr("")
    cloudinary_api_secret: SecretStr = SecretStr("")
    cloudinary_folder: str = "nexusmind/pdfs"
    firecrawl_api_key: SecretStr = SecretStr("")
    # The chat offers no web search without a key.
    tavily_api_key: SecretStr = SecretStr("")
    tavily_timeout_seconds: float = 10.0
    # Memory is off without a key.
    mem0_api_key: SecretStr = SecretStr("")
    mem0_timeout_seconds: float = 10.0

    # --- Observability ---
    langfuse_public_key: str = ""
    langfuse_secret_key: SecretStr = SecretStr("")
    langfuse_host: str = "https://cloud.langfuse.com"
    logfire_token: SecretStr = SecretStr("")
    otel_exporter_otlp_endpoint: str = ""

    # --- Worker ---
    # The worker touches this file every few seconds. Docker checks that it is fresh.
    worker_heartbeat_file: str = str(Path(tempfile.gettempdir()) / "nexusmind-worker.heartbeat")
    worker_heartbeat_seconds: float = 5.0
    # Jobs one worker process runs at the same time (one consumer each).
    worker_concurrency: int = 3
    # Reaper: work unchanged for this long is marked FAILED. A running job refreshes its row
    # at least every 4 minutes (the attempt timeout), so keep this above 240.
    stale_after_seconds: float = 300.0
    reaper_interval_seconds: float = 600.0
    # Progress of a FAILED source is kept this long. A later retry starts from the beginning.
    checkpoint_ttl_seconds: float = 24 * 3600

    # --- Limits ---
    token_quota_per_user: int = 50000

    def require_service_keys(self) -> None:
        """Raise if a key needed at startup is empty. Tests skip this check."""
        required = {
            "OPENAI_API_KEY": self.openai_api_key,
            "PINECONE_API_KEY": self.pinecone_api_key,
        }
        missing = [name for name, value in required.items() if not value.get_secret_value()]
        if missing:
            raise RuntimeError("Missing required env vars: " + ", ".join(missing))

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def cookie_secure(self) -> bool:
        """Secure cookies only in production (browsers allow plain http on localhost in dev)."""
        return self.is_production


class LocalSettings(Settings):
    """Local development. Friendly defaults."""

    app_env: AppEnv = "local"
    log_level: str = "DEBUG"
    pinecone_index: str = "nmv2local"


class TestSettings(Settings):
    """Automated tests. Isolated database and cache, no network keys needed."""

    __test__ = False  # not a pytest test class

    app_env: AppEnv = "test"
    database_url: str = "postgresql+asyncpg://nexusmind:nexusmind@localhost:5432/nexusmind_test"
    redis_url: str = "redis://localhost:6379/15"
    auth_secret: SecretStr = SecretStr("test-secret-not-for-production")


class ProductionSettings(Settings):
    """Production. Refuses to start with unsafe or missing values."""

    app_env: AppEnv = "production"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _check_required(self) -> Self:
        problems: list[str] = []
        if self.auth_secret.get_secret_value() in {"", _INSECURE_SECRET}:
            problems.append("AUTH_SECRET must be set to a strong secret")
        if not self.google_client_id or not self.google_client_secret.get_secret_value():
            problems.append("GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required")
        if not self.openai_api_key.get_secret_value():
            problems.append("OPENAI_API_KEY is required")
        if not self.pinecone_api_key.get_secret_value():
            problems.append("PINECONE_API_KEY is required")
        if "localhost" in self.database_url:
            problems.append("DATABASE_URL must not point to localhost")
        for name, url in (("AUTH_URL", self.auth_url), ("CLIENT_URL", self.client_url)):
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.hostname in _LOCAL_HOSTS:
                problems.append(f"{name} must be a public https URL")
        if problems:
            raise ValueError("Invalid production settings: " + "; ".join(problems))
        return self


class _EnvSelector(BaseSettings):
    """Reads only `APP_ENV`, to decide which settings class to build."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: AppEnv = "local"


_SETTINGS_BY_ENV: dict[str, type[Settings]] = {
    "local": LocalSettings,
    "test": TestSettings,
    "production": ProductionSettings,
}


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings for the current `APP_ENV`."""
    return _SETTINGS_BY_ENV[_EnvSelector().app_env]()
