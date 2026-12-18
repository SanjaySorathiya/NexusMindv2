"""Auth-related settings for local dev and production."""

from nexusmind.core.config import Settings


def test_client_url_defaults_to_the_next_dev_port() -> None:
    default = Settings.model_fields["client_url"].default
    assert default == "http://localhost:3001"


def test_cookie_is_not_secure_outside_production() -> None:
    assert Settings(app_env="local").cookie_secure is False
    assert Settings(app_env="test").cookie_secure is False


def test_cookie_is_secure_in_production() -> None:
    assert Settings(app_env="production").cookie_secure is True
