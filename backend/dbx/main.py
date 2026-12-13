"""FastAPI application factory and ASGI entry point."""

from fastapi import FastAPI

from dbx.api.v1 import health
from dbx.api.v1.router import api_router
from dbx.core.config import get_settings
from dbx.core.problems import register_problem_handlers


def create_app() -> FastAPI:
    """Build the ASGI app. Tests call this to get a fresh instance."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    register_problem_handlers(app)
    app.include_router(api_router)
    # Root alias for uptime monitors (Better Stack polls /healthz); hidden from OpenAPI.
    app.add_api_route("/healthz", health.healthz, methods=["GET"], include_in_schema=False)
    return app


app = create_app()
