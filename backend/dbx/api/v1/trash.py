"""The signed-in user's trash (DRO-107)."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from dbx.api.deps import CurrentUserDep
from dbx.api.v1.nodes import NodeOut
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.trash import (
    TrashedItem,
    TrashService,
    get_trash_service,
    get_trash_service_with_storage,
)

router = APIRouter(tags=["trash"])

TrashServiceDep = Annotated[TrashService, Depends(get_trash_service)]
DeletingServiceDep = Annotated[TrashService, Depends(get_trash_service_with_storage)]


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


class TrashedOut(NodeOut):
    content_type: str | None
    file_count: int = Field(description="Files that went to trash with it, itself included")
    size: int = Field(description="Their total size in bytes")
    folder_name: str | None = Field(description="The folder it was in; null = the root")
    trashed_at: datetime
    delete_at: datetime = Field(description="When it will be deleted forever")
    deleting: bool = Field(description="Deleting forever began: it cannot be restored")

    @classmethod
    def of(cls, trashed: TrashedItem) -> "TrashedOut":
        item = trashed.item
        return cls(
            id=item.id,
            kind=item.kind,
            name=item.name,
            parent_id=item.parent_id,
            content_type=trashed.content_type,
            file_count=trashed.file_count,
            size=trashed.size,
            folder_name=trashed.folder_name,
            trashed_at=trashed.trashed_at,
            delete_at=trashed.delete_at,
            deleting=trashed.deleting,
        )


class TrashList(BaseModel):
    items: list[TrashedOut]


class PurgeResult(BaseModel):
    more: bool = Field(description="True when files are left: send the same request again")


@router.post(
    "/nodes/{node_id}/trash",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Move a file, or a folder with everything in it, to trash",
    responses=_problems(404),
)
async def trash_node(
    node_id: uuid.UUID, user: CurrentUserDep, service: TrashServiceDep
) -> Response:
    await service.put(user.id, node_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/nodes/{node_id}/restore",
    summary="Bring back everything that was trashed with this item",
    description=(
        "The item returns to its folder, or to the root when that folder is gone or in trash. "
        "A folder whose name is taken there gets a number. 409 when it is being deleted forever."
    ),
    responses=_problems(404, 409),
)
async def restore_node(
    node_id: uuid.UUID, user: CurrentUserDep, service: TrashServiceDep
) -> NodeOut:
    info = await service.restore(user.id, node_id)
    return NodeOut(id=info.id, kind=info.kind, name=info.name, parent_id=info.parent_id)


@router.get("/trash", summary="What the caller moved to trash, latest first")
async def list_trash(user: CurrentUserDep, service: TrashServiceDep) -> TrashList:
    return TrashList(items=[TrashedOut.of(item) for item in await service.list_items(user.id)])


@router.delete(
    "/trash/{node_id}",
    summary="Delete one trashed item forever",
    responses=_problems(404, 503),
)
async def delete_from_trash(
    node_id: uuid.UUID, user: CurrentUserDep, service: DeletingServiceDep
) -> PurgeResult:
    return PurgeResult(more=await service.delete_forever(user.id, node_id))


@router.delete("/trash", summary="Delete everything in trash forever", responses=_problems(503))
async def empty_trash(user: CurrentUserDep, service: DeletingServiceDep) -> PurgeResult:
    return PurgeResult(more=await service.delete_forever(user.id, None))
