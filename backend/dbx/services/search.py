"""Finding the signed-in user's files and folders by name (DRO-105, DRO-123)."""

import unicodedata
import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.db import get_session
from dbx.repositories.models import Node, NodeKind
from dbx.repositories.nodes import NodeRepository
from dbx.services.files import FileInfo
from dbx.services.folders import Crumb, FolderInfo

PAGE_SIZE = 50


@dataclass(frozen=True, slots=True)
class Found[T: (FileInfo, FolderInfo)]:
    item: T
    path: list[Crumb]  # the folders it is in, the topmost first; empty at the top level


@dataclass(frozen=True, slots=True)
class SearchPage:
    folders: list[Found[FolderInfo]]
    files: list[Found[FileInfo]]
    total: int  # on all pages, folders included


class SearchService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(self, owner_id: str, text: str, offset: int = 0) -> SearchPage:
        """`PAGE_SIZE` of the owner's folders and files with every word of `text` in the name,
        wherever they are, the best matches first."""
        nodes = NodeRepository(self._session)
        words = list(dict.fromkeys(unicodedata.normalize("NFC", text).split()))
        found, total = await nodes.search(owner_id, words, offset, PAGE_SIZE)

        parents = {node.parent_id for node in found if node.parent_id}
        above = await nodes.list_ancestors(owner_id, parents) if parents else []
        folders = {node.id: node for node in above}
        ids = [node.id for node in found if node.kind == NodeKind.FOLDER]
        totals = await nodes.folder_totals(owner_id, ids) if ids else {}
        return SearchPage(
            folders=[
                Found(FolderInfo.of(node, *totals.get(node.id, (0, 0))), _path(node, folders))
                for node in found
                if node.kind == NodeKind.FOLDER
            ],
            files=[
                Found(FileInfo.of(node), _path(node, folders))
                for node in found
                if node.kind == NodeKind.FILE
            ],
            total=total,
        )


def _path(node: Node, folders: dict[uuid.UUID, Node]) -> list[Crumb]:
    path: list[Crumb] = []
    while node.parent_id is not None and node.parent_id in folders:
        node = folders[node.parent_id]
        path.insert(0, Crumb(node.id, node.name))
    return path


def get_search_service(session: Annotated[AsyncSession, Depends(get_session)]) -> SearchService:
    return SearchService(session)
