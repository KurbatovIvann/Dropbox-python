"""Presigned uploads (spec "Upload"): the browser PUTs the bytes straight to storage."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, StrictInt

from dbx.api.deps import CurrentUserDep
from dbx.api.v1.files import FileOut
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.uploads import UploadService, get_upload_service

router = APIRouter(tags=["uploads"])

UploadServiceDep = Annotated[UploadService, Depends(get_upload_service)]


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


class UploadRequest(BaseModel):
    name: str
    size: StrictInt = Field(ge=0, description="Exact size in bytes; the URL signs it")
    content_type: str = Field(default="", description="MIME type; empty = binary")
    parent_id: uuid.UUID | None = Field(default=None, description="The folder; null = the root")


class UploadTicketOut(BaseModel):
    file_id: uuid.UUID
    upload_url: str
    headers: dict[str, str] = Field(description="Send these with the PUT")
    expires_at: datetime


@router.post(
    "/uploads",
    status_code=status.HTTP_201_CREATED,
    summary="Reserve quota and get a presigned PUT URL (15 minutes)",
    responses=_problems(404, 409, 413, 422, 429, 503, 507),
)
async def start_upload(
    body: UploadRequest, user: CurrentUserDep, service: UploadServiceDep
) -> UploadTicketOut:
    ticket = await service.start(user.id, body.name, body.size, body.content_type, body.parent_id)
    return UploadTicketOut(
        file_id=ticket.file_id,
        upload_url=ticket.upload_url,
        headers=ticket.headers,
        expires_at=ticket.expires_at,
    )


@router.post(
    "/uploads/{file_id}/complete",
    summary="Check the stored object and mark the file ready",
    responses=_problems(404, 409, 503),
)
async def complete_upload(
    file_id: uuid.UUID, user: CurrentUserDep, service: UploadServiceDep
) -> FileOut:
    return FileOut.of(await service.complete(user.id, file_id))


@router.delete(
    "/uploads/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Cancel an unfinished upload; its bytes are released after its URL expires",
    responses=_problems(404, 409, 503),
)
async def cancel_upload(
    file_id: uuid.UUID, user: CurrentUserDep, service: UploadServiceDep
) -> None:
    await service.cancel(user.id, file_id)
