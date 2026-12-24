"""UploadService and FileService with in-memory repositories and storage (DRO-26)."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest

from dbx.core.errors import (
    AppError,
    ConflictError,
    FileTooLargeError,
    InvalidInputError,
    NotFoundError,
    RateLimitedError,
    StorageFullError,
    UnavailableError,
)
from dbx.repositories.models import DEFAULT_QUOTA_BYTES, Node, NodeKind, NodeStatus
from dbx.services.folders import FolderService
from dbx.services.nodes import validate_name
from dbx.services.rate_limits import UPLOAD_STARTS
from dbx.services.uploads import (
    GLOBAL_CAP_BYTES,
    MAX_FILE_BYTES,
    UNVERIFIED_CAP_BYTES,
    UPLOAD_URL_GRACE,
    UPLOAD_URL_TTL,
    UploadService,
    normalize_content_type,
)
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage


@pytest.fixture(autouse=True)
def _fake_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    use_fake_repositories(monkeypatch)


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def service(db: FakeSession, storage: FakeStorage) -> UploadService:
    return UploadService(db, storage, clock=lambda: NOW)  # type: ignore[arg-type]


async def problem(call: Any) -> AppError:
    with pytest.raises(AppError) as exc:
        await call
    return exc.value


# ---------------------------------------------------------------- start


async def test_start_reserves_creates_pending_node_and_signs_the_size(
    service: UploadService, db: FakeSession, storage: FakeStorage
) -> None:
    ticket = await service.start("alice", "report.pdf", 1234, "application/pdf")

    node = db.nodes[ticket.file_id]
    assert (node.status, node.kind, node.size, node.name) == (
        NodeStatus.PENDING,
        NodeKind.FILE,
        1234,
        "report.pdf",
    )
    assert node.storage_key == f"users/alice/{ticket.file_id}"
    assert db.users["alice"].reserved_bytes == 1234
    assert db.commits == 1
    assert storage.presigned == [(node.storage_key, 1234, "application/pdf")]
    assert ticket.expires_at == NOW + timedelta(minutes=15)
    assert ticket.headers == {"Content-Type": "application/pdf"}
    assert db.locks == ["global", "user:alice"]


async def test_start_with_empty_content_type_signs_binary(
    service: UploadService, storage: FakeStorage
) -> None:
    await service.start("alice", "blob", 0, "")

    assert storage.presigned[0][1:] == (0, "application/octet-stream")


async def test_start_over_100_mb_is_413(
    service: UploadService, db: FakeSession, storage: FakeStorage
) -> None:
    exc = await problem(service.start("alice", "big.iso", MAX_FILE_BYTES + 1, "x/y"))

    assert isinstance(exc, FileTooLargeError)
    assert (db.nodes, storage.presigned, db.commits) == ({}, [], 0)


async def test_exactly_100_mb_is_allowed(service: UploadService) -> None:
    await service.start("alice", "edge.bin", MAX_FILE_BYTES, "")


async def test_start_over_the_user_quota_is_507(
    service: UploadService, db: FakeSession, storage: FakeStorage
) -> None:
    db.users["alice"].used_bytes = DEFAULT_QUOTA_BYTES - 100
    db.users["alice"].reserved_bytes = 50

    exc = await problem(service.start("alice", "a.txt", 51, ""))

    assert isinstance(exc, StorageFullError)
    assert exc.detail == "Your storage quota is full."
    assert (db.nodes, storage.presigned) == ({}, [])


async def test_start_up_to_the_user_quota_is_allowed(
    service: UploadService, db: FakeSession
) -> None:
    db.users["alice"].used_bytes = DEFAULT_QUOTA_BYTES - 100

    await service.start("alice", "a.txt", 100, "")


async def test_start_over_the_global_cap_is_507(
    service: UploadService, db: FakeSession, storage: FakeStorage
) -> None:
    for i in range(8):
        db.add_user(f"u{i}", used=GLOBAL_CAP_BYTES // 8 - (10 if i == 0 else 0))

    exc = await problem(service.start("alice", "a.txt", 11, ""))

    assert isinstance(exc, StorageFullError)
    assert exc.detail == "The service is out of storage space."
    assert storage.presigned == []
    await service.start("alice", "a.txt", 10, "")


async def test_unverified_accounts_share_2_gb(service: UploadService, db: FakeSession) -> None:
    db.add_user("throwaway", used=UNVERIFIED_CAP_BYTES - 100).email_verified = False
    await service.start("alice", "a.txt", 200, "")  # verified: not affected
    db.users["alice"].email_verified = False

    exc = await problem(service.start("alice", "a.txt", 1, ""))

    assert (type(exc), exc.title) == (ConflictError, "Verify your email to upload")
    assert db.users["alice"].reserved_bytes == 200
    db.users["alice"].reserved_bytes = 0
    await service.start("alice", "a.txt", 100, "")


async def test_the_61st_upload_in_an_hour_is_429(service: UploadService, db: FakeSession) -> None:
    for _ in range(UPLOAD_STARTS.count):
        await service.start("alice", "a.txt", 1, "")

    exc = await problem(service.start("alice", "a.txt", 1, ""))

    assert isinstance(exc, RateLimitedError)
    assert exc.retry_after_s == 3601  # NOW is on the hour
    assert db.users["alice"].reserved_bytes == UPLOAD_STARTS.count
    db.add_user("bob")
    await service.start("bob", "a.txt", 1, "")


async def test_start_for_a_missing_user_row_is_404(service: UploadService) -> None:
    exc = await problem(service.start("nobody", "a.txt", 1, ""))

    assert isinstance(exc, NotFoundError)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "x" * 256,
        "a/b",
        "/",
        "tab\there",
        "new\nline",
        "nul\x00",
        "del\x7f",
        "c1\x85",
        "\ud800",
        "  ",
        "\u202egpj.exe",
    ],
)
async def test_invalid_names_are_422(
    service: UploadService, storage: FakeStorage, name: str
) -> None:
    exc = await problem(service.start("alice", name, 1, ""))

    assert isinstance(exc, InvalidInputError)
    assert storage.presigned == []


@pytest.mark.parametrize("name", ["a", "x" * 255, "Отчёт 2026.pdf", ".hidden", "a\\b", "😀.png"])
def test_valid_names_pass(name: str) -> None:
    assert validate_name(name) == name


@pytest.mark.parametrize(
    "content_type", ["text/plain; charset=utf-8", "image/svg+xml", "application/vnd.ms-excel"]
)
def test_valid_content_types_pass(content_type: str) -> None:
    assert normalize_content_type(content_type) == content_type


@pytest.mark.parametrize("content_type", ["text", "text/plain\r\nX-Evil: 1", "a b/c", "x/" * 200])
def test_invalid_content_types_are_422(content_type: str) -> None:
    with pytest.raises(InvalidInputError):
        normalize_content_type(content_type)


# ---------------------------------------------------------------- complete
async def test_complete_asks_storage_outside_a_transaction(
    service: UploadService,
    db: FakeSession,
    storage: FakeStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = await service.start("alice", "a.txt", 100, "")
    commits_before = db.commits
    commits_at_head: list[int] = []

    async def object_size(key: str) -> int | None:
        commits_at_head.append(db.commits)
        return 100

    monkeypatch.setattr(storage, "object_size", object_size)

    await service.complete("alice", ticket.file_id)

    assert commits_at_head == [commits_before + 1]


@pytest.fixture
async def pending(service: UploadService) -> uuid.UUID:
    return (await service.start("alice", "notes.txt", 100, "text/plain")).file_id


def key(file_id: uuid.UUID) -> str:
    return f"users/alice/{file_id}"


async def test_complete_with_the_right_size_makes_the_file_ready(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.objects[key(pending)] = 100

    info = await service.complete("alice", pending)

    assert (info.id, info.name, info.size, info.content_type) == (
        pending,
        "notes.txt",
        100,
        "text/plain",
    )
    assert db.nodes[pending].status == NodeStatus.READY
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (100, 0)
    assert storage.deleted == []


async def test_complete_is_idempotent_once_ready(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.objects[key(pending)] = 100
    await service.complete("alice", pending)
    storage.objects.clear()  # a second complete must not even HEAD

    again = await service.complete("alice", pending)

    assert again.id == pending
    assert db.users["alice"].used_bytes == 100


async def test_complete_with_a_different_size_deletes_releases_and_409s(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.objects[key(pending)] = 99

    exc = await problem(service.complete("alice", pending))

    assert isinstance(exc, ConflictError)
    assert storage.deleted == [key(pending)]
    assert db.nodes[pending].deleted_at == NOW
    assert db.nodes[pending].released_at == NOW  # the sweep must not release it again
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (0, 0)


# The PUT URL signed at `start` (node.created_at == NOW) may be used until this moment.
URL_DEADLINE = NOW + UPLOAD_URL_TTL + UPLOAD_URL_GRACE


def at(db: FakeSession, storage: FakeStorage, moment: datetime) -> UploadService:
    """The same database and storage, with the clock at `moment`."""
    return UploadService(db, storage, clock=lambda: moment)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "moment", [NOW, NOW + UPLOAD_URL_TTL, URL_DEADLINE - timedelta(microseconds=1)]
)
async def test_complete_without_the_object_while_the_url_is_valid_keeps_the_reservation(
    db: FakeSession, storage: FakeStorage, pending: uuid.UUID, moment: datetime
) -> None:
    exc = await problem(at(db, storage, moment).complete("alice", pending))

    assert isinstance(exc, ConflictError)
    assert exc.title == "Upload not finished"
    assert exc.detail is not None
    assert "not been uploaded yet" in exc.detail
    assert db.nodes[pending].status == NodeStatus.PENDING
    assert db.nodes[pending].deleted_at is None
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (0, 100)
    assert storage.deleted == []


@pytest.mark.parametrize("moment", [URL_DEADLINE, URL_DEADLINE + timedelta(hours=1)])
async def test_complete_without_the_object_after_the_url_expired_hides_it_and_keeps_the_reservation(
    db: FakeSession, storage: FakeStorage, pending: uuid.UUID, moment: datetime
) -> None:
    exc = await problem(at(db, storage, moment).complete("alice", pending))

    assert isinstance(exc, ConflictError)
    assert exc.title == "Upload expired"
    assert db.nodes[pending].deleted_at == moment
    # Never seen, so never released here: only the stale-upload sweep releases it.
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (0, 100)
    assert storage.deleted == []
    # A cancelled upload is gone: completing it again is 404 and changes nothing.
    again = await problem(at(db, storage, moment).complete("alice", pending))
    assert isinstance(again, NotFoundError)
    assert db.users["alice"].reserved_bytes == 100
    files = await FolderService(db).list_all_files("alice")  # type: ignore[arg-type]
    assert pending not in [f.id for f in files]


async def test_a_put_that_outlasts_the_url_window_stays_within_reserved_bytes(
    db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    """Regression (security review of PR #25, trickle PoC): storage checks the URL's expiry
    when a PUT starts, so a slow body can finish after any fixed grace. Complete must not
    release the bytes of an object it has not seen."""
    late = URL_DEADLINE + timedelta(minutes=5)
    exc = await problem(at(db, storage, late).complete("alice", pending))
    assert exc.title == "Upload expired"
    assert db.users["alice"].reserved_bytes == 100

    storage.objects[key(pending)] = 100  # the trickled PUT finishes now

    user = db.users["alice"]
    stored = sum(storage.objects.values())
    assert user.used_bytes + user.reserved_bytes >= stored
    again = await problem(at(db, storage, late).complete("alice", pending))
    assert isinstance(again, NotFoundError)
    assert user.reserved_bytes == 100


async def test_complete_before_the_put_then_a_late_put_is_counted_in_used(
    db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    """Regression (security review of PR #25): complete before the PUT must not release the
    reservation, or a late PUT on the still-valid URL stores bytes outside every quota."""
    early = await problem(at(db, storage, NOW + timedelta(seconds=1)).complete("alice", pending))
    assert isinstance(early, ConflictError)
    assert db.users["alice"].reserved_bytes == 100

    storage.objects[key(pending)] = 100  # the late PUT lands on the still-valid URL
    info = await at(db, storage, NOW + timedelta(minutes=14)).complete("alice", pending)

    assert info.id == pending
    assert db.nodes[pending].status == NodeStatus.READY
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (100, 0)


async def test_complete_of_another_users_upload_is_404(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.objects[key(pending)] = 100

    exc = await problem(service.complete("bob", pending))

    assert isinstance(exc, NotFoundError)
    assert db.nodes[pending].status == NodeStatus.PENDING
    assert db.users["alice"].reserved_bytes == 100


async def test_complete_of_an_unknown_id_is_404(service: UploadService) -> None:
    assert isinstance(await problem(service.complete("alice", uuid.uuid4())), NotFoundError)


async def test_complete_of_a_folder_is_404(service: UploadService, db: FakeSession) -> None:
    folder = Node(id=uuid.uuid4(), owner_id="alice", kind=NodeKind.FOLDER, name="f", size=0)
    folder.status = NodeStatus.READY
    db.nodes[folder.id] = folder

    assert isinstance(await problem(service.complete("alice", folder.id)), NotFoundError)


async def test_storage_failure_on_complete_is_503_and_keeps_the_reservation(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.error = "EndpointConnectionError"

    exc = await problem(service.complete("alice", pending))

    assert isinstance(exc, UnavailableError)
    assert db.users["alice"].reserved_bytes == 100
    assert db.nodes[pending].status == NodeStatus.PENDING


async def test_complete_racing_a_finished_complete_returns_the_file(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    storage.objects[key(pending)] = 100

    def other_complete_wins() -> None:
        db.nodes[pending].status = NodeStatus.READY
        db.users["alice"].reserved_bytes, db.users["alice"].used_bytes = 0, 100

    db.on_lock = other_complete_wins

    info = await service.complete("alice", pending)

    assert info.id == pending
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (100, 0)


async def test_complete_racing_a_release_is_409(
    service: UploadService, db: FakeSession, storage: FakeStorage, pending: uuid.UUID
) -> None:
    def other_complete_released() -> None:
        db.nodes[pending].deleted_at = NOW
        db.users["alice"].reserved_bytes = 0

    db.on_lock = other_complete_released

    exc = await problem(service.complete("alice", pending))

    assert isinstance(exc, ConflictError)
    assert db.users["alice"].reserved_bytes == 0


# ---------------------------------------------------------------- list


async def test_list_shows_only_the_callers_ready_files_newest_first(
    service: UploadService, db: FakeSession, storage: FakeStorage
) -> None:
    ids = []
    for i, owner in enumerate(["alice", "alice", "bob", "alice"]):
        file_id = (await service.start(owner, f"f{i}", 1, "")).file_id
        db.nodes[file_id].created_at = NOW + timedelta(seconds=i)
        ids.append(file_id)
    for file_id in ids[:3]:
        storage.objects[db.nodes[file_id].storage_key or ""] = 1
        await service.complete(db.nodes[file_id].owner_id, file_id)
    db.nodes[ids[0]].deleted_at = NOW  # deleted files are hidden too

    listed = await FolderService(db).list_all_files("alice")  # type: ignore[arg-type]

    assert [f.id for f in listed] == [ids[1]]
    assert [f.name for f in await FolderService(db).list_all_files("bob")] == ["f2"]  # type: ignore[arg-type]
