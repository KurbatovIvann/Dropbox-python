"""Purge of old trash (DRO-109): what the hourly job deletes forever.

It decides only what is due; `TrashService.purge_expired` checks that again under the lock and
deletes, so a user who restores an item in the meantime keeps it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.core.problems import ProblemError
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError
from dbx.repositories.trash import TrashRepository
from dbx.services.trash import KEEP_FOR, TrashService
from dbx.services.upload_sweep import SweepConfigError

MAX_STUCK = 3  # items in a row of which storage deleted nothing: it is down, stop
MAX_FILES = 500  # per run; the last round may pass it by less than one batch


@dataclass(slots=True)
class PurgeReport:
    expired: int = 0  # items that were due and still in trash
    purged: int = 0  # files deleted, bytes given back
    unpurged: int = 0  # files that storage kept: retried next run


def _now() -> datetime:
    return datetime.now(UTC)


class TrashPurger:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage,
        clock: Callable[[], datetime] = _now,
        *,
        max_files: int | None = None,
    ) -> None:
        self._session = session
        self._max_files = max_files
        self._storage = storage
        self._clock = clock

    async def run(self) -> PurgeReport:
        """Purge items trashed more than `KEEP_FOR` ago, oldest first, up to `max_files`
        (`MAX_FILES` when not given)."""
        max_files = self._max_files or MAX_FILES
        before = self._clock() - KEEP_FOR
        due = await TrashRepository(self._session).list_expired(before, max_files)
        await self._session.commit()  # end the read transaction before any network call
        trash = TrashService(self._session, self._storage, self._clock)
        report = PurgeReport()
        stuck = 0
        for node_id, owner_id in due:
            purged = await trash.purge_expired(owner_id, node_id, before)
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
                again = await trash.purge_expired(owner_id, node_id, before)
                if again is None:  # the owner's own "delete forever" finished it
                    break
                purged = again
        return report


def build_trash_purger(
    settings: Settings, session: AsyncSession, *, max_files: int | None = None
) -> TrashPurger:
    try:
        storage = S3Storage.from_settings(settings)
    except (ProblemError, StorageError) as exc:  # not configured, or a malformed endpoint
        raise SweepConfigError("file storage is not configured") from exc
    return TrashPurger(session, storage, max_files=max_files)
