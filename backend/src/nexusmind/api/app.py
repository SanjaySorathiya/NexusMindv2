"""FastAPI app factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from nexusmind.api.error_handlers import register_exception_handlers
from nexusmind.api.routers import health
from nexusmind.core.config import Settings, get_settings
from nexusmind.core.request_id import REQUEST_ID_HEADER, RequestIDMiddleware
from nexusmind.core.resources import ResourceFactory, open_resources


def create_app(
    settings: Settings | None = None,
    resource_factory: ResourceFactory = open_resources,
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
    register_exception_handlers(app)

    # Last added runs first (outermost). Request ID wraps everything.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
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
    return app
