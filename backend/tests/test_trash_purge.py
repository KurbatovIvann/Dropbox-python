"""The hourly purge of old trash with fake repositories and storage (DRO-109)."""

import uuid
from datetime import datetime, timedelta

import pytest

from dbx.core.config import Settings
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services import trash_purge
from dbx.services.trash import KEEP_FOR, PURGE_BATCH, TrashService
from dbx.services.trash_purge import MAX_STUCK, PurgeReport, TrashPurger, build_trash_purger
from dbx.services.upload_sweep import SweepConfigError
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage

OLD = NOW - KEEP_FOR - timedelta(seconds=1)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    use_fake_repositories(monkeypatch)
    session = FakeSession()
    session.add_user("alice")
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def purger(db: FakeSession, storage: FakeStorage) -> TrashPurger:
    return TrashPurger(db, storage, lambda: NOW)  # type: ignore[arg-type]


async def trashed(db: FakeSession, storage: FakeStorage, at: datetime, files: int = 1) -> Node:
    """A folder with files of 10 bytes, put in trash at that time."""

    def add(kind: NodeKind, parent: Node | None) -> Node:
        node = Node(
            id=uuid.uuid4(),
            owner_id="alice",
            parent_id=parent.id if parent else None,
            kind=kind,
            name="n",
            size=0,
            status=NodeStatus.READY,
            created_at=NOW,
        )
        db.nodes[node.id] = node
        return node

    folder = add(NodeKind.FOLDER, None)
    for _ in range(files):
        file = add(NodeKind.FILE, folder)
        file.size, file.storage_key = 10, f"users/alice/{file.id}"
        storage.objects[file.storage_key] = 10
        db.users["alice"].used_bytes += 10
    await TrashService(db, clock=lambda: at).put("alice", folder.id)  # type: ignore[arg-type]
    return folder


async def test_only_what_is_older_than_30_days_goes(
    db: FakeSession, storage: FakeStorage, purger: TrashPurger
) -> None:
    old = await trashed(db, storage, OLD, files=2)
    recent = await trashed(db, storage, NOW - KEEP_FOR)

    assert await purger.run() == PurgeReport(expired=1, purged=2)

    assert old.deleted_at is not None
    assert recent.deleted_at is None
    assert (db.users["alice"].used_bytes, len(storage.objects)) == (10, 1)
    assert await purger.run() == PurgeReport()


async def test_a_deletion_that_was_interrupted_is_finished_at_any_age(
    db: FakeSession, storage: FakeStorage, purger: TrashPurger
) -> None:
    folder = await trashed(db, storage, NOW, files=PURGE_BATCH + 1)
    service = TrashService(db, storage, lambda: NOW)  # type: ignore[arg-type]
    assert await service.delete_forever("alice", folder.id) is True

    assert await purger.run() == PurgeReport(expired=1, purged=1)
    assert folder.deleted_at is not None


async def test_a_big_item_goes_in_batches_and_a_run_has_a_limit(
    db: FakeSession, storage: FakeStorage, purger: TrashPurger, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trash_purge, "MAX_FILES", 2 * PURGE_BATCH)
    folder = await trashed(db, storage, OLD, files=2 * PURGE_BATCH + 1)

    assert await purger.run() == PurgeReport(expired=1, purged=2 * PURGE_BATCH)
    assert (folder.deleted_at, db.users["alice"].used_bytes) == (None, 10)
    assert await purger.run() == PurgeReport(expired=1, purged=1)
    assert (folder.deleted_at is not None, db.users["alice"].used_bytes) == (True, 0)


async def test_an_outage_is_reported_and_changes_nothing(
    db: FakeSession, storage: FakeStorage, purger: TrashPurger
) -> None:
    folders = [await trashed(db, storage, OLD) for _ in range(MAX_STUCK + 2)]
    storage.error = "down"

    assert await purger.run() == PurgeReport(expired=MAX_STUCK, unpurged=MAX_STUCK)

    assert all(f.deleted_at is None for f in folders)
    assert db.users["alice"].used_bytes == 10 * len(folders)
    storage.error = None
    assert await purger.run() == PurgeReport(expired=len(folders), purged=len(folders))


async def test_a_bad_object_does_not_hold_up_later_items(
    db: FakeSession, storage: FakeStorage, purger: TrashPurger, monkeypatch: pytest.MonkeyPatch
) -> None:
    await trashed(db, storage, OLD - timedelta(days=1))
    (stubborn,) = storage.objects
    later = await trashed(db, storage, OLD)
    real_delete = storage.delete

    async def delete(key: str) -> None:
        if key != stubborn:
            await real_delete(key)

    monkeypatch.setattr(storage, "delete", delete)

    assert await purger.run() == PurgeReport(expired=2, purged=1, unpurged=1)
    assert later.deleted_at is not None
    assert (list(storage.objects), db.users["alice"].used_bytes) == ([stubborn], 10)


async def test_the_state_is_checked_again_before_deleting(
    db: FakeSession, storage: FakeStorage
) -> None:
    service = TrashService(db, storage, lambda: NOW)  # type: ignore[arg-type]
    restored = await trashed(db, storage, OLD)
    await service.restore("alice", restored.id)
    again = await trashed(db, storage, OLD)
    await service.restore("alice", again.id)
    await service.put("alice", again.id)

    for folder in (restored, again):
        assert await service.purge_expired("alice", folder.id, NOW - KEEP_FOR) is None

    assert (storage.deleted, db.users["alice"].used_bytes) == ([], 20)


def test_storage_must_be_configured() -> None:
    with pytest.raises(SweepConfigError):
        build_trash_purger(Settings(_env_file=None), None)  # type: ignore[arg-type]
