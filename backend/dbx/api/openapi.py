"""The OpenAPI schema, corrected where FastAPI cannot know what this API really sends."""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI

from dbx.api.problems import PROBLEM_JSON, Problem

_PROBLEM = {"schema": {"$ref": f"#/components/schemas/{Problem.__name__}"}}


class DocumentedAPI(FastAPI):
    """Every error is documented as problem+json, as the exception handlers send it.

    FastAPI documents error bodies as application/json, and a failed validation with a body of its
    own.
    """

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema
        schema = super().openapi()
        for path in schema["paths"].values():
            for operation in path.values():
                for status, response in operation["responses"].items():
                    if int(status) >= HTTPStatus.BAD_REQUEST:
                        response["content"] = {PROBLEM_JSON: _PROBLEM}
        for unused in ("HTTPValidationError", "ValidationError"):
            schema["components"]["schemas"].pop(unused, None)
        return schema
