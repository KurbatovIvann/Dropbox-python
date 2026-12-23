"""The signed-in user's trash: put in, take back, delete forever (DRO-107).

Trashed items keep their objects and keep counting toward the quota. A trashed folder and
everything visible in it form one group, which is restored or deleted as a whole.

Deleting forever takes three steps, so that no transaction stays open across a storage call:

1. mark the group (`purge_started_at`): from here on it cannot be restored, because an object
   may already be gone;
2. delete the objects, confirm with HEAD, and give back the bytes of each confirmed file;
3. delete the folders of the group once it has no file left.

After a storage error the rest stays in trash, still marked, and the same call can be repeated.
Every change of state happens under the user row lock.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError
from dbx.repositories.trash import TrashRepository
from dbx.repositories.users import UserRepository
from dbx.services.nodes import MAX_NAME_CHARS
from dbx.services.organise import NodeInfo

KEEP_FOR = timedelta(days=30)
PURGE_BATCH = 100  # files per call, so that a call stays well inside the function time limit
PURGE_PARALLEL = 10  # storage calls at once; botocore keeps 10 connections

log = logging.getLogger("dbx.services.trash")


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


@dataclass(frozen=True, slots=True)
class Purged:
    """What one round of deleting did."""

    deleted: int  # files whose object is gone and whose bytes were given back
    failed: int  # files that storage kept; they stay in trash
    more: bool  # files are left that this round did not try


def _now() -> datetime:
    return datetime.now(UTC)


class TrashService:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session = session
        self._storage = storage
        self._clock = clock
        self._trash = TrashRepository(session)
        self._nodes = NodeRepository(session)

    async def put(self, owner_id: str, node_id: uuid.UUID) -> None:
        """Trash the owner's ready file, or folder with everything in it; 404 otherwise.

        An unfinished upload goes along with its folder. It can still be completed, and then
        it is a file in trash.
        """
        await self._lock_user(owner_id)
        node = await self._nodes.get_owned(node_id, owner_id, for_update=True)
        if node is None or node.status != NodeStatus.READY:
            raise ProblemError(404, detail="File or folder not found.")
        await self._trash.trash_tree(node, self._clock())
        await self._session.commit()

    async def restore(self, owner_id: str, node_id: uuid.UUID) -> NodeInfo:
        """Bring back what was trashed together; answers where and under which name it is now.

        It returns to its folder, or to the root when that folder is not there any more. A
        folder whose name has been taken since gets a number.
        """
        await self._lock_user(owner_id)
        root = await self._get_root(owner_id, node_id)
        if root.purge_started_at is not None:
            raise ProblemError(
                409, title="Being deleted", detail="This item is already being deleted forever."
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

    async def delete_forever(self, owner_id: str, node_id: uuid.UUID | None) -> bool:
        """Delete one trashed item, or the whole trash (null), and give back its bytes.

        Handles at most `PURGE_BATCH` files. True means there is more: call again. 503 when
        storage failed for some files; they stay in trash.
        """
        await self._lock_user(owner_id)
        if node_id is not None:
            await self._get_root(owner_id, node_id)
        purged = await self._purge(owner_id, node_id)
        if purged.failed:
            raise ProblemError(
                503, detail="Some files could not be deleted and are still in trash. Try again."
            )
        return purged.more

    async def purge_expired(
        self, owner_id: str, node_id: uuid.UUID, trashed_before: datetime
    ) -> Purged | None:
        """Delete a trashed item whose time is up, or whose deletion began and was not finished;
        at most `PURGE_BATCH` files. None, and nothing changes, when that no longer holds: the
        owner restored it, or trashed it again later."""
        await self._lock_user(owner_id)
        root = await self._trash.get_root(node_id, owner_id)
        if root is None or root.trashed_at is None:
            due = False
        else:
            due = root.purge_started_at is not None or root.trashed_at < trashed_before
        if not due:
            await self._session.commit()  # ends the transaction and its locks
            return None
        return await self._purge(owner_id, node_id)

    async def _purge(self, owner_id: str, node_id: uuid.UUID | None) -> Purged:
        """Steps 1 to 3. The caller holds the user row lock and has checked the item."""
        await self._trash.start_purge(owner_id, node_id, self._clock())
        files = await self._trash.list_files_to_purge(owner_id, node_id, PURGE_BATCH + 1)
        batch = [(node.id, node.storage_key) for node in files[:PURGE_BATCH]]
        await self._session.commit()

        deleted = failed = 0
        for start in range(0, len(batch), PURGE_PARALLEL):
            chunk = batch[start : start + PURGE_PARALLEL]
            gone = await asyncio.gather(*(self._delete_object(key) for _, key in chunk))
            confirmed = [file_id for (file_id, _), ok in zip(chunk, gone, strict=True) if ok]
            if confirmed:
                await self._give_back(owner_id, confirmed)
            deleted += len(confirmed)
            failed += len(chunk) - len(confirmed)
            if not confirmed:
                break  # storage is down: do not wait for every other file to fail too
        if failed:
            log.warning("trash: %d objects could not be deleted", failed)
        more = len(files) > PURGE_BATCH
        if failed or more:
            return Purged(deleted, failed, more)
        await self._lock_user(owner_id)
        await self._trash.finish_purge(owner_id, self._clock())
        await self._session.commit()
        return Purged(deleted, failed, more)

    async def _delete_object(self, key: str | None) -> bool:
        """True once storage confirms that the object is gone."""
        if key is None:
            return True
        if self._storage is None:
            return False
        try:
            await self._storage.delete(key)
            return await self._storage.object_size(key) is None
        except StorageError:
            return False

    async def _give_back(self, owner_id: str, ids: Sequence[uuid.UUID]) -> None:
        """Stop counting files whose objects are gone. A file that a parallel call has already
        settled is not among the locked ones, so its bytes are given back once."""
        user = await UserRepository(self._session).get_for_update(owner_id)
        files = await self._trash.lock_files(owner_id, ids)
        for file in files:
            file.deleted_at = self._clock()
        if user is not None:
            # Never below zero: the CHECK constraint would reject it.
            user.used_bytes = max(0, user.used_bytes - sum(file.size for file in files))
        await self._session.commit()

    async def _lock_user(self, owner_id: str) -> None:
        await UserRepository(self._session).get_for_update(owner_id)

    async def _get_root(self, owner_id: str, node_id: uuid.UUID) -> Node:
        root = await self._trash.get_root(node_id, owner_id)
        if root is None:
            raise ProblemError(404, detail="This item is not in trash.")
        return root

    async def _free_name(self, owner_id: str, parent_id: uuid.UUID | None, name: str) -> str:
        """`name`, or the first of "name (2)", "name (3)"... that no folder there has."""
        free, number = name, 1
        while await self._nodes.folder_name_taken(owner_id, parent_id, free):
            number += 1
            suffix = f" ({number})"
            free = name[: MAX_NAME_CHARS - len(suffix)] + suffix
        return free


def get_trash_service(session: Annotated[AsyncSession, Depends(get_session)]) -> TrashService:
    """For everything but deleting: works even when storage is not configured."""
    return TrashService(session)


def get_trash_service_with_storage(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TrashService:
    try:
        storage = S3Storage.from_settings(settings)
    except StorageError as exc:
        raise ProblemError(503, detail="File storage is unavailable.") from exc
    return TrashService(session, storage)
