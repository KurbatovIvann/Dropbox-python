"""Stale-upload sweep (DRO-38): the only releaser of uploads that `complete` never saw.

A pending upload holds its `size` in `users.reserved_bytes` until it is counted (`ready`) or
released (`released_at` set). Once its URL expired long ago (`min_age`, longer than any
plausible PUT), the sweep settles it:

* the object is there with the reserved size and the upload is still visible → count it
  (`ready`, reserved → used), as `complete` would;
* otherwise (missing, another size, or the upload was already cancelled as "Upload expired")
  → hide the node, DELETE the key, HEAD to confirm it is gone, and only then release.

Locks are taken in the same order as `complete` (user row, then node row), state is re-checked
after every lock, and no transaction stays open across a storage call. Hiding the node before
the DELETE means a concurrent `complete` can no longer make it `ready` (it gets 409), so a file
is never counted after its object was deleted. A storage error skips the node and is reported;
the next run retries it, since only a confirmed release sets `released_at`.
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
    failed: int = 0
    failed_ids: list[uuid.UUID] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Candidate:
    id: uuid.UUID
    owner_id: str
    key: str
    size: int
    hidden: bool  # soft-deleted, e.g. "Upload expired": never counted, only released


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
        return self._clock() - UPLOAD_URL_TTL - UPLOAD_URL_GRACE - self._min_age

    async def run(self) -> SweepReport:
        """Settle at most `batch_size` stale uploads, oldest first."""
        nodes = await NodeRepository(self._session).list_unreleased_uploads(
            self.cutoff(), self._batch_size
        )
        candidates = [
            _Candidate(n.id, n.owner_id, n.storage_key or "", n.size, n.deleted_at is not None)
            for n in nodes
        ]
        await self._session.commit()  # end the read transaction before any network call
        report = SweepReport(scanned=len(candidates))
        for candidate in candidates:
            try:
                outcome = await self._settle(candidate)
            except StorageError:
                outcome = _Outcome.FAILED
            if outcome is _Outcome.FAILED:
                report.failed_ids.append(candidate.id)
            setattr(report, outcome.value, getattr(report, outcome.value) + 1)
        return report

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
