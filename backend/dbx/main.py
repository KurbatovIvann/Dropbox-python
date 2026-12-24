"""FastAPI application factory and ASGI entry point."""

from pathlib import Path

from fastapi import FastAPI

from dbx.api.openapi import DocumentedAPI
from dbx.api.privacy import PublicLinkHeaders
from dbx.api.problems import register_problem_handlers
from dbx.api.v1 import health
from dbx.api.v1.router import api_router
from dbx.core.config import Settings, get_settings
from dbx.core.error_tracking import start_error_tracking


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the ASGI app. Tests call this to get a fresh instance."""
    settings = settings or get_settings()
    start_error_tracking(settings)
    app = DocumentedAPI(
        title=settings.app_name,
        version=settings.release or "local",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    register_problem_handlers(app)
    app.add_middleware(PublicLinkHeaders)
    app.include_router(api_router)
    # Root alias for uptime monitors (Better Stack polls /healthz); hidden from OpenAPI.
    app.add_api_route("/healthz", health.healthz, methods=["GET"], include_in_schema=False)
    # The SPA goes last, so API routes win. On Vercel its files are promoted to the CDN at
    # build time (DRO-12). Skipped when the SPA is not built (unit tests, `make be-dev`).
    if Path(settings.frontend_dir).is_dir():
        app.frontend("/", directory=settings.frontend_dir)
    return app


app = create_app()
