"""The signed-in user's folders: create one, open one (DRO-101)."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from dbx.api.deps import CurrentUserDep
from dbx.api.v1.files import FileOut
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.folders import FolderInfo, FolderService, get_folder_service

router = APIRouter(tags=["folders"])

FolderServiceDep = Annotated[FolderService, Depends(get_folder_service)]


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


class FolderRequest(BaseModel):
    name: str
    parent_id: uuid.UUID | None = Field(default=None, description="Null = the root")


class FolderOut(BaseModel):
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    created_at: datetime
    file_count: int = Field(description="Ready files in the folder and everything below it")
    size: int = Field(description="Their total size in bytes")

    @classmethod
    def of(cls, info: FolderInfo) -> "FolderOut":
        return cls(
            id=info.id,
            name=info.name,
            parent_id=info.parent_id,
            created_at=info.created_at,
            file_count=info.file_count,
            size=info.size,
        )


class CrumbOut(BaseModel):
    id: uuid.UUID
    name: str


class FolderContentsOut(BaseModel):
    breadcrumbs: list[CrumbOut] = Field(
        description="From the top folder down to the opened one; empty for the root"
    )
    folders: list[FolderOut] = Field(description="Sorted by name")
    files: list[FileOut] = Field(description="Ready files, newest first")


@router.post(
    "/folders",
    status_code=status.HTTP_201_CREATED,
    summary="Create a folder",
    description=(
        "404 when `parent_id` is not one of the caller's folders; 409 when a folder there "
        "already has this name, or the account is full (2,000 files and folders)."
    ),
    responses=_problems(404, 409, 422),
)
async def create_folder(
    body: FolderRequest, user: CurrentUserDep, service: FolderServiceDep
) -> FolderOut:
    return FolderOut.of(await service.create(user.id, body.name, body.parent_id))


@router.get(
    "/folders/{folder_id}",
    summary="Open a folder by id, or the top level as `root`",
    responses=_problems(404, 422),
)
async def open_folder(
    folder_id: uuid.UUID | Literal["root"], user: CurrentUserDep, service: FolderServiceDep
) -> FolderContentsOut:
    contents = await service.open(user.id, None if folder_id == "root" else folder_id)
    return FolderContentsOut(
        breadcrumbs=[CrumbOut(id=c.id, name=c.name) for c in contents.breadcrumbs],
        folders=[FolderOut.of(f) for f in contents.folders],
        files=[FileOut.of(f) for f in contents.files],
    )
