"""UploadSweeper with in-memory repositories and storage (DRO-38)."""

import uuid
from datetime import datetime, timedelta

import pytest
from pydantic import SecretStr

from dbx.core.config import Settings
from dbx.core.problems import ProblemError
from dbx.repositories.models import NodeStatus
from dbx.repositories.storage import StorageError
from dbx.services.files import FileService
from dbx.services.upload_sweep import (
    SweepConfigError,
    SweepReport,
    UploadSweeper,
    build_upload_sweeper,
)
from dbx.services.uploads import UPLOAD_URL_GRACE, UPLOAD_URL_TTL, UploadService
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage

MIN_AGE = timedelta(hours=24)
# Two days after the uploads below started (at NOW): their URLs expired long ago.
LATER = NOW + timedelta(days=2)
CUTOFF = LATER - UPLOAD_URL_TTL - UPLOAD_URL_GRACE - MIN_AGE


@pytest.fixture(autouse=True)
def _fake_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    use_fake_repositories(monkeypatch)


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


def sweeper(
    db: FakeSession, storage: FakeStorage, batch_size: int = 100, at: datetime = LATER
) -> UploadSweeper:
    return UploadSweeper(
        db,  # type: ignore[arg-type]
        storage,
        min_age=MIN_AGE,
        batch_size=batch_size,
        clock=lambda: at,
    )


def uploads(db: FakeSession, storage: FakeStorage) -> UploadService:
    return UploadService(db, storage, clock=lambda: NOW)  # type: ignore[arg-type]


async def upload(db: FakeSession, storage: FakeStorage, size: int = 100) -> uuid.UUID:
    """A pending upload started at NOW."""
    return (await uploads(db, storage).start("alice", "a.txt", size, "")).file_id


def key(file_id: uuid.UUID) -> str:
    return f"users/alice/{file_id}"


def counters(db: FakeSession) -> tuple[int, int]:
    return db.users["alice"].used_bytes, db.users["alice"].reserved_bytes


async def expire_via_complete(db: FakeSession, storage: FakeStorage, file_id: uuid.UUID) -> None:
    """`complete` after the URL window: "Upload expired", soft-deleted, reservation kept."""
    late = UploadService(db, storage, clock=lambda: NOW + timedelta(hours=1))  # type: ignore[arg-type]
    with pytest.raises(ProblemError) as exc:
        await late.complete("alice", file_id)
    assert exc.value.title == "Upload expired"


async def test_a_pending_upload_without_an_object_is_deleted_confirmed_and_released(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, released=1)
    assert storage.deleted == [key(file_id)]  # deleted anyway: a late PUT may still land
    node = db.nodes[file_id]
    assert (node.status, node.deleted_at, node.released_at) == (NodeStatus.PENDING, LATER, LATER)
    assert counters(db) == (0, 0)
    # User row, then node row, as in complete; twice: hide, then release.
    assert db.locks[-4:] == ["user:alice", f"node:{file_id}"] * 2


async def test_a_pending_upload_with_the_reserved_size_is_counted(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)
    storage.objects[key(file_id)] = 100  # uploaded, but complete was never called

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, counted=1)
    node = db.nodes[file_id]
    assert (node.status, node.deleted_at, node.released_at) == (NodeStatus.READY, None, None)
    assert counters(db) == (100, 0)
    assert storage.deleted == []


async def test_a_pending_upload_with_another_size_is_deleted_and_released(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)
    storage.objects[key(file_id)] = 99

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, released=1)
    assert key(file_id) not in storage.objects
    assert db.nodes[file_id].released_at == LATER
    assert counters(db) == (0, 0)


async def test_an_expired_upload_is_released(db: FakeSession, storage: FakeStorage) -> None:
    file_id = await upload(db, storage)
    await expire_via_complete(db, storage, file_id)
    hidden_at = db.nodes[file_id].deleted_at

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, released=1)
    assert db.nodes[file_id].deleted_at == hidden_at
    assert counters(db) == (0, 0)


async def test_an_expired_upload_whose_slow_put_landed_is_deleted_not_counted(
    db: FakeSession, storage: FakeStorage
) -> None:
    """The user was told "Upload expired": the late object is deleted, not resurrected."""
    file_id = await upload(db, storage)
    await expire_via_complete(db, storage, file_id)
    storage.objects[key(file_id)] = 100  # the trickled PUT finished after complete gave up

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, released=1)
    assert storage.objects == {}
    assert db.nodes[file_id].status == NodeStatus.PENDING
    assert counters(db) == (0, 0)


async def test_a_recent_upload_is_untouched(db: FakeSession, storage: FakeStorage) -> None:
    file_id = await upload(db, storage)
    db.nodes[file_id].created_at = CUTOFF  # its URL expired exactly MIN_AGE ago: not yet

    result = await sweeper(db, storage).run()

    assert result == SweepReport()
    assert (storage.deleted, db.locks[-1]) == ([], "user:alice")  # only start's locks
    assert db.nodes[file_id].deleted_at is None
    assert counters(db) == (0, 100)


async def test_a_second_run_changes_nothing(db: FakeSession, storage: FakeStorage) -> None:
    released, counted = await upload(db, storage), await upload(db, storage)
    storage.objects[key(counted)] = 100
    await sweeper(db, storage).run()
    storage.deleted.clear()

    again = await sweeper(db, storage).run()

    assert again == SweepReport()
    assert storage.deleted == []
    assert counters(db) == (100, 0)
    assert db.nodes[released].released_at == LATER


async def test_a_size_mismatch_released_by_complete_is_not_released_again(
    db: FakeSession, storage: FakeStorage
) -> None:
    """Regression (DRO-38 agent notes): a soft-deleted pending node from complete's size
    mismatch has already given its bytes back; releasing it again would eat another
    upload's reservation."""
    mismatched = await upload(db, storage)
    storage.objects[key(mismatched)] = 99
    with pytest.raises(ProblemError):
        await uploads(db, storage).complete("alice", mismatched)
    other = await upload(db, storage)
    db.nodes[other].created_at = LATER  # still uploading, holds its 100 bytes
    assert counters(db) == (0, 100)

    result = await sweeper(db, storage).run()

    assert result == SweepReport()
    assert counters(db) == (0, 100)


async def test_batch_size_limits_a_run_oldest_first(db: FakeSession, storage: FakeStorage) -> None:
    ids = [await upload(db, storage, size=10) for _ in range(3)]
    for i, file_id in enumerate(ids):
        db.nodes[file_id].created_at = NOW - timedelta(minutes=3 - i)

    first = await sweeper(db, storage, batch_size=2).run()

    assert first == SweepReport(scanned=2, released=2)
    assert [db.nodes[i].released_at is not None for i in ids] == [True, True, False]
    assert await sweeper(db, storage, batch_size=2).run() == SweepReport(scanned=1, released=1)


class FlakyStorage(FakeStorage):
    """Fails every call on the given keys; can keep objects through a DELETE."""

    def __init__(self) -> None:
        super().__init__()
        self.broken: set[str] = set()
        self.undeletable: set[str] = set()
        self.fail_delete = False

    async def object_size(self, key: str) -> int | None:
        if key in self.broken:
            raise StorageError("ReadTimeoutError")
        return await super().object_size(key)

    async def delete(self, key: str) -> None:
        if self.fail_delete:
            raise StorageError("EndpointConnectionError")
        if key in self.undeletable:
            self.deleted.append(key)
            return
        await super().delete(key)


async def test_a_storage_error_skips_the_node_and_the_run_goes_on(db: FakeSession) -> None:
    storage = FlakyStorage()
    broken, fine = await upload(db, storage), await upload(db, storage)
    storage.broken.add(key(broken))

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=2, released=1, failed=1, failed_ids=[broken])
    assert db.nodes[broken].deleted_at is None
    assert db.nodes[fine].released_at == LATER
    assert counters(db) == (0, 100)


async def test_a_failed_delete_keeps_the_reservation_until_a_later_run(db: FakeSession) -> None:
    storage = FlakyStorage()
    file_id = await upload(db, storage)
    storage.fail_delete = True

    failed = await sweeper(db, storage).run()

    assert failed == SweepReport(scanned=1, failed=1, failed_ids=[file_id])
    assert db.nodes[file_id].deleted_at == LATER  # hidden, so complete cannot count it now
    assert db.nodes[file_id].released_at is None
    assert counters(db) == (0, 100)

    storage.fail_delete = False
    assert await sweeper(db, storage).run() == SweepReport(scanned=1, released=1)
    assert counters(db) == (0, 0)


async def test_an_object_still_there_after_delete_keeps_the_reservation(db: FakeSession) -> None:
    storage = FlakyStorage()
    file_id = await upload(db, storage)
    storage.objects[key(file_id)] = 5
    storage.undeletable.add(key(file_id))

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, failed=1, failed_ids=[file_id])
    assert db.nodes[file_id].released_at is None
    assert counters(db) == (0, 100)


async def test_counters_below_the_node_size_are_left_for_a_human(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)
    db.users["alice"].reserved_bytes = 40

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, failed=1, failed_ids=[file_id])
    assert (storage.deleted, db.nodes[file_id].deleted_at) == ([], None)
    assert counters(db) == (0, 40)


async def test_counters_that_drop_before_the_release_are_left_for_a_human(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)

    def drop_on_second_lock() -> None:
        if db.locks.count("user:alice") == 3:  # start, hide, release
            db.users["alice"].reserved_bytes = 0

    db.on_lock = drop_on_second_lock

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, failed=1, failed_ids=[file_id])
    assert db.nodes[file_id].released_at is None


# ---------------------------------------------------------------- hidden uploads (DRO-118)

URL_EXPIRED = NOW + UPLOAD_URL_TTL + UPLOAD_URL_GRACE + timedelta(seconds=1)


async def test_a_cancelled_upload_is_released_once_its_url_expired(
    db: FakeSession, storage: FakeStorage
) -> None:
    cancelled, running = await upload(db, storage), await upload(db, storage)
    await uploads(db, storage).cancel("alice", cancelled)
    storage.objects[key(cancelled)] = 100

    before = await sweeper(db, storage, at=NOW + UPLOAD_URL_TTL).run()
    assert before == SweepReport()  # a PUT may still start
    assert counters(db) == (0, 200)

    after = await sweeper(db, storage, at=URL_EXPIRED).run()

    assert after == SweepReport(scanned=1, released=1)
    assert storage.objects == {}
    assert counters(db) == (0, 100)  # the running upload is left alone
    assert db.nodes[running].deleted_at is None


async def test_an_object_that_lands_after_an_early_release_is_deleted(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)
    await uploads(db, storage).cancel("alice", file_id)
    await sweeper(db, storage, at=URL_EXPIRED).run()
    storage.objects[key(file_id)] = 100  # a PUT that began before the URL expired

    assert await sweeper(db, storage, at=URL_EXPIRED + timedelta(hours=1)).run() == SweepReport()
    assert storage.objects == {}
    assert db.nodes[file_id].storage_key == key(file_id)  # still watched

    storage.objects[key(file_id)] = 100  # an even slower one
    await sweeper(db, storage).run()

    assert storage.objects == {}
    assert db.nodes[file_id].storage_key is None  # for good
    assert counters(db) == (0, 0)


async def test_a_late_object_that_cannot_be_deleted_is_reported_and_retried(
    db: FakeSession,
) -> None:
    storage = FlakyStorage()
    file_id = await upload(db, storage)
    await uploads(db, storage).cancel("alice", file_id)
    await sweeper(db, storage, at=URL_EXPIRED).run()
    storage.objects[key(file_id)] = 100
    storage.undeletable.add(key(file_id))

    assert await sweeper(db, storage).run() == SweepReport(failed=1, failed_ids=[file_id])
    storage.undeletable.clear()
    storage.fail_delete = True
    assert await sweeper(db, storage).run() == SweepReport(failed=1, failed_ids=[file_id])
    storage.fail_delete = False

    assert await sweeper(db, storage).run() == SweepReport()
    assert storage.objects == {}
    assert db.nodes[file_id].storage_key is None


# ---------------------------------------------------------------- concurrency with complete


async def test_complete_that_wins_the_lock_first_makes_the_sweep_skip(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)
    storage.objects[key(file_id)] = 100

    def complete_won() -> None:
        db.nodes[file_id].status = NodeStatus.READY
        db.users["alice"].reserved_bytes, db.users["alice"].used_bytes = 0, 100

    db.on_lock = complete_won

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, skipped=1)
    assert storage.deleted == []
    assert counters(db) == (100, 0)


async def test_a_release_by_another_sweep_after_the_delete_makes_this_one_skip(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await upload(db, storage)

    def other_sweep_released() -> None:
        if db.locks.count("user:alice") == 3:  # start, hide, release
            db.nodes[file_id].released_at = LATER
            db.users["alice"].reserved_bytes = 0

    db.on_lock = other_sweep_released

    result = await sweeper(db, storage).run()

    assert result == SweepReport(scanned=1, skipped=1)
    assert counters(db) == (0, 0)


async def test_complete_during_the_sweep_cannot_count_an_object_being_deleted(
    db: FakeSession,
) -> None:
    """A very late PUT lands after the sweep's HEAD; complete HEADs it, then the sweep hides,
    deletes and releases before complete gets the locks. Complete must not mark ready a file
    whose object is gone."""
    file_id = await upload(db, FakeStorage())
    reports: list[SweepReport] = []

    class SweepBetweenHeadAndLock(FakeStorage):
        async def object_size(self, key: str) -> int | None:
            if reports or self.deleted:  # the sweep's own calls
                return await super().object_size(key)
            reports.append(SweepReport())
            reports[0] = await sweeper(db, self).run()
            return 100  # what complete saw just before the sweep's DELETE

    storage = SweepBetweenHeadAndLock()
    with pytest.raises(ProblemError) as exc:
        await UploadService(db, storage, clock=lambda: LATER).complete("alice", file_id)  # type: ignore[arg-type]

    assert exc.value.status == 409
    assert reports == [SweepReport(scanned=1, released=1)]
    assert db.nodes[file_id].status == NodeStatus.PENDING
    assert counters(db) == (0, 0)


# ---------------------------------------------------------------- wiring


def test_build_without_storage_is_a_config_error(db: FakeSession) -> None:
    with pytest.raises(SweepConfigError):
        build_upload_sweeper(Settings(_env_file=None), db)  # type: ignore[arg-type]


def test_build_reads_age_and_batch_size_from_settings(db: FakeSession) -> None:
    settings = Settings(
        _env_file=None,
        storage_endpoint_url="http://storage.test",
        storage_bucket="b",
        storage_access_key_id="k",
        storage_secret_access_key=SecretStr("s"),
        sweep_min_age_hours=48,
        sweep_batch_size=7,
    )

    built = build_upload_sweeper(settings, db)  # type: ignore[arg-type]

    assert built._batch_size == 7
    assert built.cutoff() < built._clock() - timedelta(hours=48)


async def deleted_file(db: FakeSession, storage: FakeStorage) -> uuid.UUID:
    """Uploaded, completed and deleted forever at NOW; then the same PUT is sent again."""
    file_id = await upload(db, storage)
    storage.objects[key(file_id)] = 100
    await uploads(db, storage).complete("alice", file_id)
    await FileService(db, storage, lambda: NOW).delete("alice", file_id)  # type: ignore[arg-type]
    assert storage.objects == {}
    storage.objects[key(file_id)] = 100
    return file_id


async def test_a_put_repeated_after_the_file_was_deleted_is_swept(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await deleted_file(db, storage)
    in_time, expired = NOW + UPLOAD_URL_TTL, NOW + UPLOAD_URL_TTL + timedelta(minutes=2)

    await sweeper(db, storage, at=in_time).run()
    assert storage.objects  # the URL still works: checked once it does not
    assert await sweeper(db, storage, at=expired).run() == SweepReport()
    assert (storage.objects, counters(db)) == ({}, (0, 0))

    storage.objects[key(file_id)] = 100  # that PUT began in time and ended only now
    await sweeper(db, storage).run()
    assert storage.objects == {}
    assert db.nodes[file_id].storage_key is None  # nothing left to watch


async def test_a_visible_or_trashed_file_is_never_watched(
    db: FakeSession, storage: FakeStorage
) -> None:
    visible, trashed = await upload(db, storage), await upload(db, storage)
    for file_id in (visible, trashed):
        storage.objects[key(file_id)] = 100
        await uploads(db, storage).complete("alice", file_id)
    db.nodes[trashed].trashed_at = NOW
    db.nodes[trashed].purge_started_at = NOW

    await sweeper(db, storage).run()

    assert set(storage.objects) == {key(visible), key(trashed)}
    assert counters(db) == (200, 0)


async def test_a_late_object_of_a_deleted_file_that_stays_is_reported_and_retried(
    db: FakeSession, storage: FakeStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    file_id = await deleted_file(db, storage)

    async def fail(key: str) -> None:
        raise StorageError("down")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "delete", fail)
        assert await sweeper(db, storage).run() == SweepReport(failed=1, failed_ids=[file_id])
    assert db.nodes[file_id].storage_key is not None

    assert await sweeper(db, storage).run() == SweepReport()
    assert storage.objects == {}
