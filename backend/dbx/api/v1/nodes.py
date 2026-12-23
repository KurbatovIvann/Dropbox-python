"""What files and folders have in common: rename and move (DRO-102)."""

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator

from dbx.api.deps import CurrentUserDep
from dbx.core.problems import PROBLEM_JSON, Problem
from dbx.services.organise import UNSET, OrganiseService, get_organise_service

router = APIRouter(tags=["nodes"])


def _problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": Problem, "content": {PROBLEM_JSON: {}}} for code in codes}


class NodeChange(BaseModel):
    """Only the members that are sent change; send at least one."""

    name: str | None = None
    parent_id: uuid.UUID | None = Field(
        default=None, description="The new folder; an explicit null = the root"
    )

    @model_validator(mode="after")
    def _something_to_change(self) -> "NodeChange":
        if not self.model_fields_set:
            raise ValueError("Send a name, a parent_id or both.")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("The name cannot be null.")
        return self


class NodeOut(BaseModel):
    id: uuid.UUID
    kind: Literal["file", "folder"]
    name: str
    parent_id: uuid.UUID | None


@router.patch(
    "/nodes/{node_id}",
    summary="Rename or move a file or a folder, or both in one step",
    description=(
        "404 when the item or the destination is not one of the caller's; 409 when a folder "
        "would end up inside itself or next to a folder of the same name."
    ),
    responses=_problems(404, 409, 422),
)
async def change_node(
    node_id: uuid.UUID,
    body: NodeChange,
    user: CurrentUserDep,
    service: Annotated[OrganiseService, Depends(get_organise_service)],
) -> NodeOut:
    info = await service.change(
        user.id,
        node_id,
        name=body.name,
        parent_id=body.parent_id if "parent_id" in body.model_fields_set else UNSET,
    )
    return NodeOut(id=info.id, kind=info.kind, name=info.name, parent_id=info.parent_id)
