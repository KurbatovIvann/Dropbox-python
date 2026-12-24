"""Search in the signed-in user's files and folders (DRO-105, DRO-123)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StringConstraints

from dbx.api.deps import CurrentUserDep
from dbx.api.v1.files import FileOut
from dbx.api.v1.folders import CrumbOut, FolderOut
from dbx.services.folders import Crumb
from dbx.services.search import PAGE_SIZE, SearchService, get_search_service

router = APIRouter(tags=["files"])

# Postgres text cannot hold a NUL character, so a query with one is refused here.
SearchText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=2, max_length=255, pattern=r"^[^\x00]*$"),
    Query(description="Parts of a name, in any order. Case does not matter."),
]
PATH = Field(description="The folders it is in, the topmost first; empty at the top level")


class FoundFileOut(FileOut):
    path: list[CrumbOut] = PATH


class FoundFolderOut(FolderOut):
    path: list[CrumbOut] = PATH


class SearchResults(BaseModel):
    folders: list[FoundFolderOut]
    items: list[FoundFileOut] = Field(description="The files")
    total: int = Field(description="Matches on all pages, folders included; 0 past the last page")


def _crumbs(path: list[Crumb]) -> list[CrumbOut]:
    return [CrumbOut(id=crumb.id, name=crumb.name) for crumb in path]


@router.get(
    "/search",
    summary=f"The caller's folders and files by name, {PAGE_SIZE} at a time",
    description="All folders are searched. Folders come before files, better matches first.",
)
async def search(
    q: SearchText,
    user: CurrentUserDep,
    service: Annotated[SearchService, Depends(get_search_service)],
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> SearchResults:
    page = await service.search(user.id, q, offset)
    return SearchResults(
        folders=[
            FoundFolderOut(**FolderOut.of(f.item).model_dump(), path=_crumbs(f.path))
            for f in page.folders
        ],
        items=[
            FoundFileOut(**FileOut.of(f.item).model_dump(), path=_crumbs(f.path))
            for f in page.files
        ],
        total=page.total,
    )
