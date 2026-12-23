"""Search in the signed-in user's files (DRO-105)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, StringConstraints

from dbx.api.deps import CurrentUserDep
from dbx.api.v1.files import FileOut
from dbx.services.search import MAX_RESULTS, SearchService, get_search_service

router = APIRouter(tags=["files"])

# Postgres text cannot hold a NUL character, so a query with one is refused here.
SearchText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=255, pattern=r"^[^\x00]*$"),
    Query(description="Part of a file name. Case does not matter."),
]


class FolderRef(BaseModel):
    id: uuid.UUID
    name: str


class FoundFileOut(FileOut):
    folder: FolderRef | None
    """The folder the file is in; null at the top level."""


class SearchResults(BaseModel):
    items: list[FoundFileOut]


@router.get("/search", summary=f"The caller's files by name, the newest {MAX_RESULTS}")
async def search(
    q: SearchText,
    user: CurrentUserDep,
    service: Annotated[SearchService, Depends(get_search_service)],
) -> SearchResults:
    return SearchResults(
        items=[
            FoundFileOut(
                **FileOut.of(found.file).model_dump(),
                folder=(
                    FolderRef(id=found.folder_id, name=found.folder_name)
                    if found.folder_id is not None and found.folder_name is not None
                    else None
                ),
            )
            for found in await service.files(user.id, q)
        ]
    )
