"""Deleting from trash forever: when the owner asks (DRO-107), or when the time is up (DRO-109).

It takes three steps, so that no transaction stays open across a storage call:

1. mark the group (`purge_started_at`): from here on it cannot be restored, because an object
   may already be gone;
2. delete the objects, confirm with HEAD, and give back the bytes of each confirmed file;
3. delete the folders of the group once it has no file left.

After a storage error the rest stays in trash, still marked, and the same call can be repeated.
Every change of state happens under the user row lock.

The hourly run decides only what is due; the state is checked again under the lock, so a user who
restores an item in the meantime keeps it.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.clock import Clock, utc_now
from dbx.core.errors import NotFoundError, UnavailableError
from dbx.repositories.storage import ObjectStorage, StorageError
from dbx.repositories.trash import TrashRepository
from dbx.repositories.users import UserRepository
from dbx.services.trash import KEEP_FOR, NOT_IN_TRASH

PURGE_BATCH = 100  # files per call, so that a call stays well inside the function time limit
PURGE_PARALLEL = 10  # storage calls at once; botocore keeps 10 connections
MAX_STUCK = 3  # items in a row of which storage deleted nothing: it is down, stop
MAX_FILES = 500  # per run; the last round may pass it by less than one batch

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Purged:
    """What one round of deleting did."""

    deleted: int  # files whose object is gone and whose bytes were given back
    failed: int  # files that storage kept; they stay in trash
    more: bool  # files are left that this round did not try


@dataclass(slots=True)
class PurgeReport:
    expired: int = 0  # items that were due and still in trash
    purged: int = 0  # files deleted, bytes given back
    unpurged: int = 0  # files that storage kept: retried next run


class TrashPurger:
    def __init__(
        self, session: AsyncSession, storage: ObjectStorage, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._storage = storage
        self._clock = clock
        self._trash = TrashRepository(session)

    async def run(self, max_files: int = MAX_FILES) -> PurgeReport:
        """Purge items trashed more than `KEEP_FOR` ago, oldest first, up to `max_files`."""
        before = self._clock() - KEEP_FOR
        due = await self._trash.list_expired(before, max_files)
        await self._session.commit()  # end the read transaction before any network call
        report = PurgeReport()
        stuck = 0
        for node_id, owner_id in due:
            purged = await self.purge_expired(owner_id, node_id, before)
            if purged is None:
                continue
            report.expired += 1
            while True:
                report.purged += purged.deleted
                report.unpurged += purged.failed
                # One bad object must not keep every later item in trash, but an outage must not
                # be tried item by item either.
                stuck = stuck + 1 if purged.failed and not purged.deleted else 0
                if stuck >= MAX_STUCK or report.purged >= max_files:
                    return report
                if purged.failed or not purged.more:
                    break
                again = await self.purge_expired(owner_id, node_id, before)
                if again is None:  # the owner's own "delete forever" finished it
                    break
                purged = again
        return report

    async def delete_forever(self, owner_id: str, node_id: uuid.UUID | None) -> bool:
        """Delete one trashed item, or the whole trash (null), and give back its bytes.

        Handles at most `PURGE_BATCH` files. True means there is more: call again.
        `UnavailableError` when storage failed for some files; they stay in trash.
        """
        await self._lock_user(owner_id)
        if node_id is not None and await self._trash.get_root(node_id, owner_id) is None:
            raise NotFoundError(NOT_IN_TRASH)
        purged = await self._purge(owner_id, node_id)
        if purged.failed:
            raise UnavailableError(
                "Some files could not be deleted and are still in trash. Try again."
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
