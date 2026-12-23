"""The signed-in user's folders: create one, open one (DRO-101)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.users import UserRepository
from dbx.services.files import FileInfo
from dbx.services.nodes import check_place, get_folder, validate_name


@dataclass(frozen=True, slots=True)
class FolderInfo:
    id: uuid.UUID
    name: str
    parent_id: uuid.UUID | None
    created_at: datetime
    file_count: int  # ready files in the folder and everything below it
    size: int  # their bytes

    @classmethod
    def of(cls, node: Node, file_count: int = 0, size: int = 0) -> "FolderInfo":
        return cls(node.id, node.name, node.parent_id, node.created_at, file_count, size)


@dataclass(frozen=True, slots=True)
class Crumb:
    id: uuid.UUID
    name: str


@dataclass(frozen=True, slots=True)
class FolderContents:
    breadcrumbs: list[Crumb]  # from the top folder down to the opened one; empty for the root
    folders: list[FolderInfo]
    files: list[FileInfo]


class FolderService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, owner_id: str, name: str, parent_id: uuid.UUID | None) -> FolderInfo:
        """Create a folder in `parent_id` (null = root); 409 when the name is taken there.

        The user row lock serialises creates, so the check cannot race; the unique index
        `uq_nodes_folder_name` guards the rule against any code that skips the lock.
        """
        name = validate_name(name, "folder")
        nodes = NodeRepository(self._session)
        if await UserRepository(self._session).get_for_update(owner_id) is None:
            raise ProblemError(404, detail="User not found.")  # current_user creates it first
        await check_place(nodes, owner_id, parent_id)
        if await nodes.folder_name_taken(owner_id, parent_id, name):
            raise ProblemError(
                409, title="Name taken", detail="A folder with this name already exists here."
            )
        folder = await nodes.add(
            Node(
                id=uuid.uuid4(),
                owner_id=owner_id,
                parent_id=parent_id,
                kind=NodeKind.FOLDER,
                name=name,
                status=NodeStatus.READY,
            )
        )
        await self._session.commit()
        return FolderInfo.of(folder)

    async def open(self, owner_id: str, folder_id: uuid.UUID | None) -> FolderContents:
        """What a folder (null = root) holds; 404 when it is not one of the owner's folders."""
        nodes = NodeRepository(self._session)
        path: list[Node] = []
        if folder_id is not None:
            await get_folder(nodes, owner_id, folder_id)
            path = list(await nodes.list_path(owner_id, folder_id))
        return FolderContents(
            breadcrumbs=[Crumb(node.id, node.name) for node in path],
            folders=[
                FolderInfo.of(node, count, size)
                for node, count, size in await nodes.list_subfolders(owner_id, folder_id)
            ],
            files=[
                FileInfo.of(node) for node in await nodes.list_files_in_folder(owner_id, folder_id)
            ],
        )


def get_folder_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> FolderService:
    return FolderService(session)
