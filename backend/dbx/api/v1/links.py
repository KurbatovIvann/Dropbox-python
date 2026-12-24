"""Public links: the owner's side (signed in) and the visitor's side (no sign-in)."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from dbx.api.deps import CurrentUserDep, client_address
from dbx.api.v1.files import FileLinkOut
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.links import (
    MAX_DOWNLOADS,
    LinkInfo,
    LinkService,
    PublicLinkService,
    Reason,
    get_link_service,
    get_public_link_service,
    get_public_link_service_with_storage,
)

LinkServiceDep = Annotated[LinkService, Depends(get_link_service)]
PublicLinkServiceDep = Annotated[PublicLinkService, Depends(get_public_link_service)]
AddressDep = Annotated[str, Depends(client_address)]


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


router = APIRouter(tags=["links"])
public_router = APIRouter(prefix="/public/links", tags=["public links"])


class LinkRequest(BaseModel):
    days: Literal[1, 7, 30] = Field(description="How long the link works")


class LinkOut(BaseModel):
    id: uuid.UUID
    token: str = Field(description="The secret part of the link's address")
    node_id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime
    expires_at: datetime
    download_count: int
    max_downloads: int = Field(description="The link stops working after this many")
    paused: bool = Field(description="Visitors reported it, so it does not work any more")

    @classmethod
    def of(cls, info: LinkInfo) -> "LinkOut":
        return cls(
            id=info.id,
            token=info.token,
            node_id=info.node_id,
            name=info.name,
            size=info.size,
            content_type=info.content_type,
            created_at=info.created_at,
            expires_at=info.expires_at,
            download_count=info.download_count,
            max_downloads=MAX_DOWNLOADS,
            paused=info.paused,
        )


class LinkList(BaseModel):
    items: list[LinkOut]


class SharedFileOut(BaseModel):
    kind: Literal["file"] = "file"
    name: str
    size: int
    content_type: str | None
    expires_at: datetime


class ReportIn(BaseModel):
    reason: Reason


@router.post(
    "/nodes/{node_id}/link",
    status_code=status.HTTP_201_CREATED,
    summary="Create a public link to a file",
    description=(
        "403 with `code: email_not_verified` when the caller's email is not verified; "
        "409 at 50 active links, or when a link to this file was paused after reports; "
        "429 after 20 new links in a day."
    ),
    responses=_problems(403, 404, 409, 422, 429),
)
async def create_link(
    node_id: uuid.UUID, body: LinkRequest, user: CurrentUserDep, service: LinkServiceDep
) -> LinkOut:
    return LinkOut.of(await service.create(user.id, node_id, body.days))


@router.get("/links", summary="The caller's links that have not expired, newest first")
async def list_links(user: CurrentUserDep, service: LinkServiceDep) -> LinkList:
    return LinkList(items=[LinkOut.of(info) for info in await service.list_active(user.id)])


@router.delete(
    "/links/{link_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Turn a link off at once",
    responses=_problems(404),
)
async def turn_off_link(link_id: uuid.UUID, user: CurrentUserDep, service: LinkServiceDep) -> None:
    await service.turn_off(user.id, link_id)


@public_router.get(
    "/{token}",
    summary="What a link leads to",
    description="The same 404 for every link that does not work, whatever the reason.",
    responses=_problems(404, 429),
)
async def open_link(
    token: str, address: AddressDep, service: PublicLinkServiceDep
) -> SharedFileOut:
    shared = await service.open(token, address)
    return SharedFileOut(
        name=shared.name,
        size=shared.size,
        content_type=shared.content_type,
        expires_at=shared.expires_at,
    )


@public_router.post(
    "/{token}/download",
    summary="A short-lived address to download the file; counts as one download",
    responses=_problems(404, 429, 503),
)
async def download_link(
    token: str,
    address: AddressDep,
    service: Annotated[PublicLinkService, Depends(get_public_link_service_with_storage)],
) -> FileLinkOut:
    link = await service.download(token, address)
    return FileLinkOut(url=link.url, expires_at=link.expires_at)


@public_router.get(
    "/{token}/preview",
    summary="A short-lived address that shows the shared picture; not counted as a download",
    description="Only PNG, JPEG, GIF, WebP and AVIF up to 20 MB, else 415.",
    responses=_problems(404, 415, 429, 503),
)
async def preview_link(
    token: str,
    address: AddressDep,
    service: Annotated[PublicLinkService, Depends(get_public_link_service_with_storage)],
) -> FileLinkOut:
    link = await service.preview(token, address)
    return FileLinkOut(url=link.url, expires_at=link.expires_at)


@public_router.post(
    "/{token}/report",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Report a link; it is paused after reports from 3 different addresses",
    responses=_problems(404, 422, 429),
)
async def report_link(
    token: str, body: ReportIn, address: AddressDep, service: PublicLinkServiceDep
) -> None:
    await service.report(token, address, body.reason)
