"""The signed-in user's file list (spec "List"), delete (DRO-61) and download (DRO-80)."""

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

_NOT_FOUND_OR_UNAVAILABLE: dict[int | str, dict[str, Any]] = {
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
    responses=_NOT_FOUND_OR_UNAVAILABLE,
)
async def delete_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> Response:
    await service.delete(user.id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class DownloadLinkOut(BaseModel):
    url: str = Field(description="Presigned GET; the response saves the file under its name")
    expires_at: datetime = Field(description="UTC; the URL is valid for 5 minutes")


@router.get(
    "/files/{file_id}/download",
    summary="A short-lived link to download one of the caller's ready files",
    description=(
        "Only signs: the browser fetches the bytes from storage, which answers with "
        "`Content-Disposition: attachment` and the original name. 404 when the id is not one "
        "of the caller's ready files (another user's, unknown, deleted, trashed or pending). "
        "429 after 600 downloads and previews in an hour."
    ),
    responses={
        **_NOT_FOUND_OR_UNAVAILABLE,
        429: {"model": Problem, "content": {PROBLEM_JSON: {}}},
    },
)
async def download_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> DownloadLinkOut:
    link = await service.download(user.id, file_id)
    return DownloadLinkOut(url=link.url, expires_at=link.expires_at)
