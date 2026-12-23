"""Stale-upload sweep (DRO-38, DRO-118, DRO-120): the only releaser of uploads `complete` never saw.

A pending upload holds its `size` in `users.reserved_bytes` until it is counted (`ready`) or
released (`released_at` set). The sweep settles it once its URL expired

* long ago (`min_age`, longer than any plausible PUT), while it is visible: a slow upload may
  still be on its way and must not be lost;
* at all, when it is hidden (cancelled by its owner, or "Upload expired"): nobody waits for it.

Settling means:

* the object is there with the reserved size and the upload is still visible → count it
  (`ready`, reserved → used), as `complete` would;
* otherwise (missing, another size, or the upload was already cancelled as "Upload expired")
  → hide the node, DELETE the key, HEAD to confirm it is gone, and only then release.

Locks are taken in the same order as `complete` (user row, then node row), state is re-checked
after every lock, and no transaction stays open across a storage call. Hiding the node before
the DELETE means a concurrent `complete` can no longer make it `ready` (it gets 409), so a file
is never counted after its object was deleted. A storage error skips the node and is reported;
the next run retries it, since only a confirmed release sets `released_at`.

A PUT that began before the URL expired can still end after an early release. So every run looks
at the keys of released uploads again and deletes what landed there, until `min_age` has passed.
Then the node gives up its key (`storage_key` null) and is never looked at again.

A file deleted forever is watched the same way: its upload URL may still have been valid, so the
same PUT could put the object back after its bytes were given back. This also deletes the object
of a file whose own DELETE failed.
"""

import enum
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeStatus, User
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError
from dbx.repositories.users import UserRepository
from dbx.services.uploads import UPLOAD_URL_GRACE, UPLOAD_URL_TTL


class SweepConfigError(Exception):
    """Storage is not configured or its endpoint is invalid."""


class _Outcome(enum.Enum):
    COUNTED = "counted"
    RELEASED = "released"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(slots=True)
class SweepReport:
    """Counts per outcome. `failed_ids` stay for the next run (storage error or bad counters)."""

    scanned: int = 0
    counted: int = 0  # the object was there with the reserved size: node ready, reserved → used
    released: int = 0  # key deleted and confirmed gone, reservation released
    skipped: int = 0  # settled by a concurrent request (e.g. complete) since it was selected
    failed: int = 0  # also a late object that could not be deleted
    failed_ids: list[uuid.UUID] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Candidate:
    id: uuid.UUID
    owner_id: str
    key: str
    size: int
    created_at: datetime


def _now() -> datetime:
    return datetime.now(UTC)


def _holds_reservation(node: Node | None) -> bool:
    return node is not None and node.status == NodeStatus.PENDING and node.released_at is None


class UploadSweeper:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage,
        *,
        min_age: timedelta,
        batch_size: int,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session = session
        self._storage = storage
        self._min_age = min_age
        self._batch_size = batch_size
        self._clock = clock

    def cutoff(self) -> datetime:
        """Uploads created before this have had an expired URL for at least `min_age`."""
        return self.hidden_cutoff() - self._min_age

    def hidden_cutoff(self) -> datetime:
        """Uploads created before this can no longer start a PUT."""
        return self._clock() - UPLOAD_URL_TTL - UPLOAD_URL_GRACE

    async def run(self) -> SweepReport:
        """Settle at most `batch_size` uploads, then check the keys of as many released ones and
        of as many deleted files."""
        repo = NodeRepository(self._session)
        released = await repo.list_released_uploads(self._batch_size)
        deleted = await repo.take_deleted_files(
            self.hidden_cutoff(), self._batch_size, self._clock()
        )
        watched = [self._candidate(n) for n in (*released, *deleted)]
        nodes = await repo.list_unreleased_uploads(
            self.cutoff(), self.hidden_cutoff(), self._batch_size
        )
        candidates = [self._candidate(n) for n in nodes]
        await self._session.commit()  # end the transaction before any network call
        report = SweepReport(scanned=len(candidates))
        for candidate in candidates:
            try:
                outcome = await self._settle(candidate)
            except StorageError:
                outcome = _Outcome.FAILED
            if outcome is _Outcome.FAILED:
                report.failed_ids.append(candidate.id)
            setattr(report, outcome.value, getattr(report, outcome.value) + 1)
        for candidate in watched:
            try:
                clean = await self._delete_late_object(candidate)
            except StorageError:
                clean = False
            if not clean:
                report.failed += 1
                report.failed_ids.append(candidate.id)
        return report

    @staticmethod
    def _candidate(node: Node) -> _Candidate:
        return _Candidate(
            node.id, node.owner_id, node.storage_key or "", node.size, node.created_at
        )

    async def _delete_late_object(self, c: _Candidate) -> bool:
        """Delete what landed after the release or the delete; False when it is still there."""
        final = c.created_at < self.cutoff()  # read before the HEAD: no PUT can end after it
        if await self._storage.object_size(c.key) is not None:
            await self._storage.delete(c.key)
            if await self._storage.object_size(c.key) is not None:
                return False
        if final:
            _, node = await self._lock(c)
            if node is not None:
                node.storage_key = None
            await self._session.commit()
        return True

    async def _settle(self, c: _Candidate) -> _Outcome:
        stored = await self._storage.object_size(c.key)
        user, node = await self._lock(c)
        if node is None or not _holds_reservation(node):
            await self._session.commit()
            return _Outcome.SKIPPED
        if user is None or user.reserved_bytes < node.size:
            await self._session.commit()
            return _Outcome.FAILED  # counters disagree with the node: leave it for a human
        if stored == node.size and node.deleted_at is None:
            node.status = NodeStatus.READY
            user.reserved_bytes -= node.size
            user.used_bytes += node.size
            await self._session.commit()
            return _Outcome.COUNTED
        # Hide it first, so a concurrent complete cannot count it after the DELETE below.
        if node.deleted_at is None:
            node.deleted_at = self._clock()
        await self._session.commit()
        return await self._delete_then_release(c)

    async def _delete_then_release(self, c: _Candidate) -> _Outcome:
        # Unconditional: a late PUT may have written the key after the first HEAD.
        await self._storage.delete(c.key)
        if await self._storage.object_size(c.key) is not None:
            return _Outcome.FAILED  # not confirmed gone: keep the reservation
        user, node = await self._lock(c)
        if node is None or not _holds_reservation(node):
            await self._session.commit()
            return _Outcome.SKIPPED
        if user is None or user.reserved_bytes < node.size:
            await self._session.commit()
            return _Outcome.FAILED
        user.reserved_bytes -= node.size
        node.released_at = self._clock()
        if c.created_at < self.cutoff():
            node.storage_key = None  # no PUT can still be running: nothing left to watch
        await self._session.commit()
        return _Outcome.RELEASED

    async def _lock(self, c: _Candidate) -> tuple[User | None, Node | None]:
        """Lock the user row, then the node row: the same order as `complete`."""
        user = await UserRepository(self._session).get_for_update(c.owner_id)
        node = await NodeRepository(self._session).get_for_update(c.id)
        return user, node


def build_upload_sweeper(settings: Settings, session: AsyncSession) -> UploadSweeper:
    """A sweeper on the configured storage, with the age and batch size from settings."""
    try:
        storage = S3Storage.from_settings(settings)
    except (ProblemError, StorageError) as exc:  # not configured, or a malformed endpoint
        raise SweepConfigError("file storage is not configured") from exc
    return UploadSweeper(
        session,
        storage,
        min_age=timedelta(hours=settings.sweep_min_age_hours),
        batch_size=settings.sweep_batch_size,
    )
