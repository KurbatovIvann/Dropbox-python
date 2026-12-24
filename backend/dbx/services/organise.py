"""Rename and move the signed-in user's files and folders (DRO-102)."""

import enum
import uuid
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.db import get_session
from dbx.core.errors import ConflictError, NotFoundError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.users import UserRepository
from dbx.services.nodes import check_folder_name, get_folder, validate_name


class Unset(enum.Enum):
    """Leave `parent_id` as it is; None already means the root."""

    UNSET = enum.auto()


UNSET: Literal[Unset.UNSET] = Unset.UNSET


@dataclass(frozen=True, slots=True)
class NodeInfo:
    id: uuid.UUID
    kind: Literal["file", "folder"]
    name: str
    parent_id: uuid.UUID | None  # null = the root

    @classmethod
    def of(cls, node: Node) -> "NodeInfo":
        kind: Literal["file", "folder"] = "folder" if node.kind == NodeKind.FOLDER else "file"
        return cls(node.id, kind, node.name, node.parent_id)


class OrganiseService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def change(
        self,
        owner_id: str,
        node_id: uuid.UUID,
        *,
        name: str | None = None,
        parent_id: uuid.UUID | Unset | None = UNSET,
    ) -> NodeInfo:
        """Rename the owner's ready file or folder (`name`), move it (`parent_id`), or both.

        `NotFoundError` when the item or the destination is not the owner's, `ConflictError` when a
        folder would end up inside itself, or next to a folder of the same name.

        Every move runs under the user row lock (user, then node, as everywhere), so the folders
        above the destination cannot change between the check for a cycle and the commit.
        """
        nodes = NodeRepository(self._session)
        user = await UserRepository(self._session).get_for_update(owner_id)
        node = await nodes.get_owned(node_id, owner_id, for_update=True)
        if user is None or node is None or node.status != NodeStatus.READY:
            raise NotFoundError("File or folder not found.")
        is_folder = node.kind == NodeKind.FOLDER
        new_name = node.name
        if name is not None:
            new_name = validate_name(name, "folder" if is_folder else "file")
        new_parent = node.parent_id if parent_id is UNSET else parent_id
        if new_parent is not None and new_parent != node.parent_id:
            await get_folder(nodes, owner_id, new_parent)
            path = await nodes.list_path(owner_id, new_parent)
            if any(folder.id == node.id for folder in path):
                raise ConflictError(
                    title="Folder inside itself",
                    detail="A folder cannot be moved into itself or into a folder inside it.",
                )
        if is_folder:
            await check_folder_name(nodes, owner_id, new_parent, new_name, ignore=node.id)
        node.name = new_name
        node.parent_id = new_parent
        await self._session.commit()
        return NodeInfo.of(node)


def get_organise_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OrganiseService:
    return OrganiseService(session)
