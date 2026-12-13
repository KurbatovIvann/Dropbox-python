"""Acceptance tests for DRO-38 (stale-upload sweep), written by QA from the "Done when".

Unit level: in-memory repositories and storage. Each test names the criterion it checks.
The Postgres + MinIO side is in tests/integration/test_upload_sweep_acceptance.py.
"""

import uuid
from datetime import datetime, timedelta

import pytest

from dbx.core.config import Settings
from dbx.core.problems import ProblemError
from dbx.repositories.models import NodeStatus
from dbx.services.upload_sweep import UploadSweeper
from dbx.services.uploads import UPLOAD_URL_TTL, UploadService
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage

DAY = timedelta(hours=24)


@pytest.fixture(autouse=True)
def _fake_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    use_fake_repositories(monkeypatch)


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


def default_min_age() -> timedelta:
    return timedelta(hours=Settings(_env_file=None).sweep_min_age_hours)


def sweeper(db: FakeSession, storage: FakeStorage, at: datetime | None = None) -> UploadSweeper:
    clock = at or NOW + 3 * DAY  # three days after the uploads started: URLs long expired
    return UploadSweeper(
        db,  # type: ignore[arg-type]
        storage,
        min_age=default_min_age(),
        batch_size=1000,
        clock=lambda: clock,
    )


async def start(
    db: FakeSession, storage: FakeStorage, user: str = "alice", size: int = 100
) -> uuid.UUID:
    service = UploadService(db, storage, clock=lambda: NOW)  # type: ignore[arg-type]
    return (await service.start(user, "a.bin", size, "")).file_id


def key(file_id: uuid.UUID, user: str = "alice") -> str:
    return f"users/{user}/{file_id}"


def assert_counters_match_nodes(db: FakeSession) -> None:
    """used = sum of ready files; reserved = sum of pending files not yet released."""
    for user_id, user in db.users.items():
        nodes = [n for n in db.nodes.values() if n.owner_id == user_id]
        ready = sum(n.size for n in nodes if n.status == NodeStatus.READY)
        held = sum(
            n.size for n in nodes if n.status == NodeStatus.PENDING and n.released_at is None
        )
        assert (user.used_bytes, user.reserved_bytes) == (ready, held), user_id


# ------------------------------------------- criterion 1: URL expired more than N hours ago


def test_the_default_age_covers_the_longest_plausible_put() -> None:
    """N >= the longest plausible PUT, e.g. 24 h."""
    assert default_min_age() >= DAY


@pytest.mark.parametrize(
    ("expired_ago_minus_n", "swept"),
    [
        (-timedelta(minutes=1), False),  # URL expired N h - 1 min ago: a PUT may still run
        (-timedelta(hours=23), False),  # expired 1 h ago
        (timedelta(minutes=5), True),  # expired N h + 5 min ago
        (timedelta(days=30), True),
    ],
)
async def test_only_uploads_whose_url_expired_more_than_n_hours_ago_are_handled(
    db: FakeSession, expired_ago_minus_n: timedelta, swept: bool
) -> None:
    storage = FakeStorage()
    file_id = await start(db, storage)
    url_expired_at = NOW + UPLOAD_URL_TTL
    run_at = url_expired_at + default_min_age() + expired_ago_minus_n

    report = await sweeper(db, storage, at=run_at).run()

    assert report.scanned == (1 if swept else 0)
    assert (db.nodes[file_id].released_at is not None) is swept
    assert db.users["alice"].reserved_bytes == (0 if swept else 100)
    assert (key(file_id) in storage.deleted) is swept


# ------------------------------------- criterion 2: never release before the confirmation


class SpyStorage(FakeStorage):
    """Records, for every storage call, what the database said at that moment."""

    def __init__(self, db: FakeSession, file_id: uuid.UUID, *, keep_after_delete: bool) -> None:
        super().__init__()
        self._db, self._id, self._keep = db, file_id, keep_after_delete
        self.calls: list[tuple[str, int | None, int, bool]] = []

    def _snapshot(self, op: str, result: int | None) -> None:
        node = self._db.nodes[self._id]
        reserved = self._db.users["alice"].reserved_bytes
        self.calls.append((op, result, reserved, node.released_at is not None))

    async def object_size(self, key: str) -> int | None:
        result = await super().object_size(key)
        self._snapshot("head", result)
        return result

    async def delete(self, key: str) -> None:
        if self._keep:
            self.deleted.append(key)  # storage acknowledged, but the object is still there
        else:
            await super().delete(key)
        self._snapshot("delete", None)


@pytest.mark.parametrize("stored", [None, 99])  # no object, or an object of another size
async def test_the_key_is_deleted_and_confirmed_gone_before_the_reservation_is_released(
    db: FakeSession, stored: int | None
) -> None:
    file_id = await start(db, FakeStorage())
    storage = SpyStorage(db, file_id, keep_after_delete=False)
    if stored is not None:
        storage.objects[key(file_id)] = stored

    await sweeper(db, storage).run()

    ops = [op for op, *_ in storage.calls]
    assert "delete" in ops
    last_delete = len(ops) - 1 - ops[::-1].index("delete")
    confirm = storage.calls[last_delete + 1 :]
    assert confirm and confirm[0][:2] == ("head", None), storage.calls  # HEAD says gone
    # At every storage call, including the confirming HEAD, the bytes were still reserved.
    assert all(reserved == 100 and not released for _, _, reserved, released in storage.calls)
    assert db.users["alice"].reserved_bytes == 0
    assert db.nodes[file_id].released_at is not None


async def test_an_object_that_survives_the_delete_keeps_its_reservation_on_every_run(
    db: FakeSession,
) -> None:
    file_id = await start(db, FakeStorage())
    storage = SpyStorage(db, file_id, keep_after_delete=True)
    storage.objects[key(file_id)] = 7  # wrong size: must be deleted, but the DELETE is lost

    for _ in range(3):
        await sweeper(db, storage).run()

    assert db.users["alice"].reserved_bytes == 100
    assert db.nodes[file_id].released_at is None
    assert db.nodes[file_id].status == NodeStatus.PENDING


# ---------------------------- criterion 2 + 3: counted or released, exactly once, idempotent


async def test_every_stale_upload_is_settled_once_and_counters_match_the_nodes(
    db: FakeSession,
) -> None:
    storage = FakeStorage()
    service = UploadService(db, storage, clock=lambda: NOW)  # type: ignore[arg-type]
    late = UploadService(db, storage, clock=lambda: NOW + timedelta(hours=1))  # type: ignore[arg-type]

    missing = await start(db, storage)
    counted = await start(db, storage, size=30)
    storage.objects[key(counted)] = 30
    wrong = await start(db, storage, size=40)
    storage.objects[key(wrong)] = 41
    expired = await start(db, storage, size=50)
    with pytest.raises(ProblemError):
        await late.complete("alice", expired)  # "Upload expired": hidden, bytes kept
    completed = await start(db, storage, size=60)
    storage.objects[key(completed)] = 60
    await service.complete("alice", completed)
    mismatched = await start(db, storage, size=70)
    storage.objects[key(mismatched)] = 71
    with pytest.raises(ProblemError):
        await service.complete("alice", mismatched)  # released by complete already
    recent = await start(db, storage, size=80)
    db.nodes[recent].created_at = NOW + 3 * DAY  # still uploading at sweep time
    bobs = await start(db, storage, user="bob", size=90)
    assert_counters_match_nodes(db)

    first = await sweeper(db, storage).run()

    assert (first.counted, first.released, first.failed) == (1, 4, 0)
    assert db.nodes[counted].status == NodeStatus.READY
    for released in (missing, wrong, expired, bobs):
        assert db.nodes[released].released_at is not None
    assert db.nodes[recent].released_at is None
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (30 + 60, 80)
    assert (db.users["bob"].used_bytes, db.users["bob"].reserved_bytes) == (0, 0)
    assert set(storage.objects) == {key(counted), key(completed)}
    assert_counters_match_nodes(db)

    for _ in range(2):  # idempotent: later runs find nothing and change nothing
        again = await sweeper(db, storage).run()
        assert (again.scanned, again.counted, again.released) == (0, 0, 0)
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (90, 80)
    assert_counters_match_nodes(db)
