"""The signed-in user's file list (spec "List")."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from dbx.api.deps import CurrentUserDep
from dbx.services.files import FileInfo, FileService, get_file_service

router = APIRouter(tags=["files"])


class FileOut(BaseModel):
    id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime

    @classmethod
    def of(cls, info: FileInfo) -> "FileOut":
        return cls(
            id=info.id,
            name=info.name,
            size=info.size,
            content_type=info.content_type,
            created_at=info.created_at,
        )


class FileList(BaseModel):
    items: list[FileOut]


@router.get("/files", summary="The caller's ready files, newest first")
async def list_files(
    user: CurrentUserDep, service: Annotated[FileService, Depends(get_file_service)]
) -> FileList:
    return FileList(items=[FileOut.of(f) for f in await service.list_files(user.id)])
