"""The signed-in user's trash: put in, take back, list (DRO-107).

Trashed items keep their objects and keep counting toward the quota. A trashed folder and
everything visible in it form one group, which is restored or deleted as a whole.

Deleting forever is `dbx.services.trash_purge`. Every change of state happens under the user row
lock.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.clock import Clock, utc_now
from dbx.core.errors import ConflictError, NotFoundError
from dbx.repositories.models import NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.trash import TrashRepository
from dbx.repositories.users import UserRepository
from dbx.services.nodes import MAX_NAME_CHARS
from dbx.services.organise import NodeInfo

KEEP_FOR = timedelta(days=30)
NOT_IN_TRASH = "This item is not in trash."


@dataclass(frozen=True, slots=True)
class TrashedItem:
    item: NodeInfo
    content_type: str | None
    file_count: int  # ready files that went to trash with it, itself included
    size: int  # their bytes
    folder_name: str | None  # where it was; null = the root
    trashed_at: datetime
    delete_at: datetime
    deleting: bool  # "delete forever" began, so it cannot be restored


class TrashService:
    def __init__(self, session: AsyncSession, clock: Clock = utc_now) -> None:
        self._session = session
        self._clock = clock
        self._trash = TrashRepository(session)
        self._nodes = NodeRepository(session)

    async def put(self, owner_id: str, node_id: uuid.UUID) -> None:
        """Trash the owner's ready file, or folder with everything in it.

        An unfinished upload goes along with its folder. It can still be completed, and then
        it is a file in trash.
        """
        await UserRepository(self._session).get_for_update(owner_id)
        node = await self._nodes.get_owned(node_id, owner_id, for_update=True)
        if node is None or node.status != NodeStatus.READY:
            raise NotFoundError("File or folder not found.")
        await self._trash.trash_tree(node, self._clock())
        await self._session.commit()

    async def restore(self, owner_id: str, node_id: uuid.UUID) -> NodeInfo:
        """Bring back what was trashed together; answers where and under which name it is now.

        It returns to its folder, or to the root when that folder is not there any more. A
        folder whose name has been taken since gets a number.
        """
        await UserRepository(self._session).get_for_update(owner_id)
        root = await self._trash.get_root(node_id, owner_id)
        if root is None:
            raise NotFoundError(NOT_IN_TRASH)
        if root.purge_started_at is not None:
            raise ConflictError(
                title="Being deleted", detail="This item is already being deleted forever."
            )
        if (
            root.parent_id is not None
            and await self._nodes.get_owned(root.parent_id, owner_id) is None
        ):
            root.parent_id = None
        if root.kind == NodeKind.FOLDER:
            root.name = await self._free_name(owner_id, root.parent_id, root.name)
        info = NodeInfo.of(root)
        await self._session.flush()
        await self._trash.restore_group(owner_id, root.id)
        await self._session.commit()
        return info

    async def list_items(self, owner_id: str) -> list[TrashedItem]:
        """What the user trashed, latest first, without what only went along with a folder."""
        items = []
        for node, folder, count, size in await self._trash.list_roots(owner_id):
            trashed_at = node.trashed_at or self._clock()  # never null here
            items.append(
                TrashedItem(
                    item=NodeInfo.of(node),
                    content_type=node.content_type,
                    file_count=count,
                    size=size,
                    folder_name=folder.name if folder else None,
                    trashed_at=trashed_at,
                    delete_at=trashed_at + KEEP_FOR,
                    deleting=node.purge_started_at is not None,
                )
            )
        return items

    async def _free_name(self, owner_id: str, parent_id: uuid.UUID | None, name: str) -> str:
        """`name`, or the first of "name (2)", "name (3)"... that no folder there has."""
        free, number = name, 1
        while await self._nodes.folder_name_taken(owner_id, parent_id, free):
            number += 1
            suffix = f" ({number})"
            free = name[: MAX_NAME_CHARS - len(suffix)] + suffix
        return free
