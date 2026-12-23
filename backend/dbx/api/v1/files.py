"""The signed-in user's file list (spec "List") and delete (DRO-61)."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from dbx.api.deps import CurrentUserDep
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.files import (
    FileInfo,
    FileService,
    get_file_service,
    get_file_service_with_storage,
)

router = APIRouter(tags=["files"])

_DELETE_PROBLEMS: dict[int | str, dict[str, Any]] = {
    code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in (404, 503)
}


class FileOut(BaseModel):
    id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime
    parent_id: uuid.UUID | None = Field(description="The folder it is in; null = the root")

    @classmethod
    def of(cls, info: FileInfo) -> "FileOut":
        return cls(
            id=info.id,
            name=info.name,
            size=info.size,
            content_type=info.content_type,
            created_at=info.created_at,
            parent_id=info.parent_id,
        )


class FileList(BaseModel):
    items: list[FileOut]


@router.get("/files", summary="The caller's ready files, newest first")
async def list_files(
    user: CurrentUserDep, service: Annotated[FileService, Depends(get_file_service)]
) -> FileList:
    return FileList(items=[FileOut.of(f) for f in await service.list_files(user.id)])


@router.delete(
    "/files/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete one of the caller's ready files and its stored object",
    description=(
        "404 when the id is not one of the caller's ready files: another user's file, an "
        "unknown or already deleted id, or a pending upload (its reservation stays with the "
        "upload flow)."
    ),
    responses=_DELETE_PROBLEMS,
)
async def delete_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> Response:
    await service.delete(user.id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
