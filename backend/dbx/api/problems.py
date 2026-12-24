"""RFC 9457 problem details (application/problem+json) for every error response.

The only place that knows which status code an application error has.
"""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from dbx.core.error_tracking import report_error
from dbx.core.errors import (
    AppError,
    ConflictError,
    FileTooLargeError,
    ForbiddenError,
    InvalidInputError,
    NoPreviewError,
    NotFoundError,
    RateLimitedError,
    StorageFullError,
    UnavailableError,
)

PROBLEM_JSON = "application/problem+json"

STATUS_OF: dict[type[AppError], HTTPStatus] = {
    InvalidInputError: HTTPStatus.UNPROCESSABLE_CONTENT,
    ForbiddenError: HTTPStatus.FORBIDDEN,
    NotFoundError: HTTPStatus.NOT_FOUND,
    ConflictError: HTTPStatus.CONFLICT,
    FileTooLargeError: HTTPStatus.CONTENT_TOO_LARGE,
    NoPreviewError: HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
    RateLimitedError: HTTPStatus.TOO_MANY_REQUESTS,
    StorageFullError: HTTPStatus.INSUFFICIENT_STORAGE,
    UnavailableError: HTTPStatus.SERVICE_UNAVAILABLE,
}


class Problem(BaseModel):
    """RFC 9457 problem details object. Extra members are allowed by the RFC."""

    model_config = ConfigDict(extra="allow")

    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None


class ProblemError(Exception):
    """An error that exists only in HTTP, such as a missing token. Services raise `AppError`."""

    def __init__(
        self,
        status: int,
        *,
        detail: str | None = None,
        title: str | None = None,
        type_: str = "about:blank",
        headers: dict[str, str] | None = None,
        **extensions: Any,
    ) -> None:
        super().__init__(detail or title or HTTPStatus(status).phrase)
        self.status = status
        self.detail = detail
        self.title = title or HTTPStatus(status).phrase
        self.type = type_
        self.headers = headers or {}
        self.extensions = extensions


def problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    """`responses=` for a route that can answer with these problems."""
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


def problem_response(
    problem: Problem,
    headers: dict[str, str] | None = None,
    background: BackgroundTask | None = None,
) -> JSONResponse:
    """Serialize a problem with the right media type."""
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(exclude_none=True),
        media_type=PROBLEM_JSON,
        headers=headers,
        background=background,
    )


async def _problem_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)  # noqa: S101 - narrowed by registration
    return problem_response(
        Problem.model_validate(
            {
                "type": exc.type,
                "title": exc.title,
                "status": exc.status,
                "detail": exc.detail,
                "instance": request.url.path,
                **exc.extensions,
            }
        ),
        headers=exc.headers,
    )


async def _app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AppError)  # noqa: S101 - narrowed by registration
    status = STATUS_OF[type(exc)]
    problem = Problem(
        title=exc.title or status.phrase,
        status=status.value,
        detail=exc.detail,
        instance=request.url.path,
    )
    if exc.code is not None:
        problem = Problem.model_validate({**problem.model_dump(), "code": exc.code})
    headers = {"Retry-After": str(exc.retry_after_s)} if isinstance(exc, RateLimitedError) else {}
    return problem_response(problem, headers)


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101 - narrowed by registration
    detail = exc.detail if isinstance(exc.detail, str) else None
    return problem_response(
        Problem(
            title=HTTPStatus(exc.status_code).phrase,
            status=exc.status_code,
            detail=detail,
            instance=request.url.path,
        ),
        headers=dict(exc.headers or {}),
    )


async def _validation_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101 - narrowed by registration
    status = HTTPStatus.UNPROCESSABLE_CONTENT
    return problem_response(
        Problem.model_validate(
            {
                "title": status.phrase,
                "status": status.value,
                "detail": "Request validation failed.",
                "instance": request.url.path,
                "errors": jsonable_encoder(exc.errors()),
            }
        )
    )


async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Say nothing about the cause, and report it once the answer is sent. Starlette then raises
    `exc` again, so the server logs the traceback too."""
    status = HTTPStatus.INTERNAL_SERVER_ERROR
    return problem_response(
        Problem(
            title=status.phrase,
            status=status.value,
            detail="Something went wrong on our side.",
            instance=request.url.path,
        ),
        background=BackgroundTask(report_error, exc, route=_route_template(request)),
    )


def _route_template(request: Request) -> str:
    """Such as `GET /files/{file_id}`: as in its router, without the prefix of the API."""
    path = getattr(request.scope.get("route"), "path", "unknown route")
    return f"{request.method} {path}"


def register_problem_handlers(app: FastAPI) -> None:
    """Make every error path return problem+json."""
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(ProblemError, _problem_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
