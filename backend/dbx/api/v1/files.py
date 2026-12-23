"""The signed-in user's files: list, delete (DRO-61), download (DRO-80), preview (DRO-106)."""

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


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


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
    responses=_problems(404, 503),
)
async def delete_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> Response:
    await service.delete(user.id, file_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class FileLinkOut(BaseModel):
    url: str = Field(description="Presigned GET; the browser fetches the bytes from storage")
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
    responses=_problems(404, 429, 503),
)
async def download_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> FileLinkOut:
    link = await service.download(user.id, file_id)
    return FileLinkOut(url=link.url, expires_at=link.expires_at)


@router.get(
    "/files/{file_id}/preview",
    summary="A 5-minute link that shows a picture or a PDF in the browser",
    description=(
        "Only PNG, JPEG, GIF, WebP, AVIF and PDF, else 415. The link answers with a type from "
        "this list, whatever type the file was uploaded with. 404 as for the download, "
        "and 429 from the same count."
    ),
    responses=_problems(404, 415, 429, 503),
)
async def preview_file(
    file_id: uuid.UUID,
    user: CurrentUserDep,
    service: Annotated[FileService, Depends(get_file_service_with_storage)],
) -> FileLinkOut:
    link = await service.preview(user.id, file_id)
    return FileLinkOut(url=link.url, expires_at=link.expires_at)
