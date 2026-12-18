"""Google OAuth client (Authlib). Built once at startup, used by the auth routes."""

from typing import Any

from authlib.integrations.starlette_client import OAuth

from nexusmind.core.config import Settings

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"
GOOGLE_SCOPE = "openid email profile"


def build_google_client(settings: Settings) -> Any:
    """Register Google with OpenID discovery. No network call happens until the first login."""
    oauth = OAuth()
    oauth.register(
        "google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url=GOOGLE_METADATA_URL,
        client_kwargs={"scope": GOOGLE_SCOPE},
    )
    return oauth.google
