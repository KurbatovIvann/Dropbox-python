"""RFC 9457 problem details (application/problem+json) for every error response."""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_JSON = "application/problem+json"


class Problem(BaseModel):
    """RFC 9457 problem details object. Extra members are allowed by the RFC."""

    model_config = ConfigDict(extra="allow")

    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None


class ProblemError(Exception):
    """Raise from any layer to return a problem+json response."""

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


def problem_response(problem: Problem, headers: dict[str, str] | None = None) -> JSONResponse:
    """Serialize a problem with the right media type."""
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(exclude_none=True),
        media_type=PROBLEM_JSON,
        headers=headers,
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
    """Say nothing about the cause. Starlette raises `exc` again after the answer is sent, so
    the server still logs the traceback."""
    status = HTTPStatus.INTERNAL_SERVER_ERROR
    return problem_response(
        Problem(
            title=status.phrase,
            status=status.value,
            detail="Something went wrong on our side.",
            instance=request.url.path,
        )
    )


def register_problem_handlers(app: FastAPI) -> None:
    """Make every error path return problem+json."""
    app.add_exception_handler(ProblemError, _problem_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
