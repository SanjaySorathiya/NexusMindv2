"""FastAPI app factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from nexusmind.api.error_handlers import register_exception_handlers
from nexusmind.api.routers import health
from nexusmind.api.routers.user import router as user_router
from nexusmind.auth.google import build_google_client
from nexusmind.auth.routes import router as auth_router
from nexusmind.chat.routes import router as chat_router
from nexusmind.conversations.routes import router as conversations_router
from nexusmind.core.config import Settings, get_settings
from nexusmind.core.request_id import REQUEST_ID_HEADER, RequestIDMiddleware
from nexusmind.core.resources import ResourceFactory, open_api_resources
from nexusmind.memory.routes import router as memory_router
from nexusmind.sources.routes import router as sources_router
from nexusmind.workspaces.routes import router as workspaces_router


def create_app(
    settings: Settings | None = None,
    resource_factory: ResourceFactory = open_api_resources,
) -> FastAPI:
    """Build the app. Tests pass their own `settings` and `resource_factory`."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resources = await resource_factory(settings)
        app.state.resources = resources
        try:
            yield
        finally:
            await resources.close()

    app = FastAPI(title="NexusMind API", lifespan=lifespan)
    app.state.settings = settings
    app.state.google = build_google_client(settings)
    register_exception_handlers(app)

    # Last added runs first (outermost). Request ID wraps everything.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    # Holds only the short-lived Google OAuth state. Login sessions use the `session` table.
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.auth_secret.get_secret_value(),
        session_cookie="nexusmind_oauth",
        max_age=600,
        same_site="lax",
        https_only=settings.cookie_secure,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.client_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Conversation-Id", REQUEST_ID_HEADER],
    )
    app.add_middleware(RequestIDMiddleware)

    # One router per feature module. Later phases add theirs here.
    app.include_router(health.router)
    app.include_router(auth_router)
    app.include_router(user_router)
    app.include_router(workspaces_router)
    app.include_router(sources_router)
    app.include_router(conversations_router)
    app.include_router(chat_router)
    app.include_router(memory_router)
    return app
