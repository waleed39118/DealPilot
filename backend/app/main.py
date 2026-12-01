"""
HTTP application: ``uvicorn app.main:create_app --factory``.

Security defaults: strict CORS from settings, security headers on every response, no
server banner details, and unified JSON errors that never include internal exception text.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.api.routes_app import router as app_router
from app.api.routes_public import router as public_router
from app.api.routes_webhooks import router as webhook_router
from app.api.routes_webhooks import voice_router
from app.core.config import Settings, get_settings
from app.core.errors import DealPilotError
from app.db.repositories import create_pool
from app.domain.deal_state import InvalidTransitionError
from app.domain.workflow import ConcurrencyError
from app.services import Overrides, build_services

logger = logging.getLogger("dealpilot.api")

_SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def create_app(settings: Settings | None = None, overrides: Overrides | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.database_url is None:
            raise RuntimeError("DATABASE_URL is required")
        pool = await create_pool(settings.database_url.get_secret_value())
        app.state.services = await build_services(settings, pool, overrides)
        try:
            yield
        finally:
            await pool.close()

    app = FastAPI(
        title="DealPilot API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if settings.is_live else "/docs",
        redoc_url=None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "X-Tenant-Id"],
    )

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(DealPilotError)
    async def domain_error(_: Request, exc: DealPilotError) -> JSONResponse:
        if isinstance(exc, (InvalidTransitionError, ConcurrencyError)):
            code = 409
        elif exc.retryable:
            code = 503
        else:
            code = 422
        logger.info("request failed: %s", exc)
        return JSONResponse(
            {"error": exc.category.value, "message": exc.message[:300]}, status_code=code
        )

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unexpected error")
        return JSONResponse({"error": "internal", "message": "unexpected error"}, status_code=500)

    app.include_router(public_router)
    app.include_router(app_router)
    app.include_router(webhook_router)
    app.include_router(voice_router)
    return app
