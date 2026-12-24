"""FileService: delete (DRO-61), download (DRO-80) and preview (DRO-106), all in memory."""

import uuid
from datetime import timedelta
from typing import Any

import pytest

from dbx.core.errors import (
    AppError,
    NoPreviewError,
    NotFoundError,
    RateLimitedError,
    UnavailableError,
)
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.storage import object_key
from dbx.services.files import FILE_URL_TTL, FileService, preview_type
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage


@pytest.fixture(autouse=True)
def _fake_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    use_fake_repositories(monkeypatch)


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice", used=300, reserved=50)
    session.add_user("bob", used=10)
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def service(db: FakeSession, storage: FakeStorage) -> FileService:
    return FileService(db, storage, clock=lambda: NOW)  # type: ignore[arg-type]


def add_file(
    db: FakeSession,
    storage: FakeStorage,
    owner: str = "alice",
    size: int = 100,
    status: NodeStatus = NodeStatus.READY,
) -> uuid.UUID:
    file_id = uuid.uuid4()
    key = object_key(owner, file_id)
    db.nodes[file_id] = Node(
        id=file_id,
        owner_id=owner,
        kind=NodeKind.FILE,
        name="a.txt",
        size=size,
        content_type="text/plain",
        storage_key=key,
        status=status,
        created_at=NOW,
    )
    storage.objects[key] = size
    return file_id


async def problem(call: Any) -> AppError:
    with pytest.raises(AppError) as exc:
        await call
    return exc.value


async def test_delete_hides_the_file_uncounts_it_and_deletes_the_object(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)

    await service.delete("alice", file_id)

    assert db.nodes[file_id].deleted_at == NOW
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (200, 50)
    assert storage.deleted == [object_key("alice", file_id)]
    assert await service.list_files("alice") == []


async def test_delete_commits_the_counters_before_the_storage_call(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    seen: list[tuple[int, Any]] = []
    real_delete = storage.delete

    async def delete(key: str) -> None:
        seen.append((db.commits, db.nodes[file_id].deleted_at))
        await real_delete(key)

    storage.delete = delete  # type: ignore[method-assign]

    await service.delete("alice", file_id)

    assert seen == [(1, NOW)]


async def test_delete_locks_the_user_before_the_node(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)

    await service.delete("alice", file_id)

    assert db.locks[0] == "user:alice"


async def test_a_repeated_delete_is_404_and_changes_nothing(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    await service.delete("alice", file_id)

    exc = await problem(service.delete("alice", file_id))

    assert isinstance(exc, NotFoundError)
    assert db.users["alice"].used_bytes == 200
    assert storage.deleted == [object_key("alice", file_id)]


async def test_another_users_file_is_404_and_changes_nothing(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage, owner="bob", size=10)

    exc = await problem(service.delete("alice", file_id))

    assert isinstance(exc, NotFoundError)
    assert exc.detail == "File not found."
    assert db.nodes[file_id].deleted_at is None
    assert (db.users["alice"].used_bytes, db.users["bob"].used_bytes) == (300, 10)
    assert storage.deleted == []


async def test_an_unknown_id_is_404_with_the_same_detail(service: FileService) -> None:
    exc = await problem(service.delete("alice", uuid.uuid4()))

    assert (type(exc), exc.detail) == (NotFoundError, "File not found.")


async def test_a_pending_upload_is_404_and_keeps_its_reservation(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage, size=50, status=NodeStatus.PENDING)

    exc = await problem(service.delete("alice", file_id))

    assert isinstance(exc, NotFoundError)
    assert db.nodes[file_id].deleted_at is None
    assert (db.users["alice"].used_bytes, db.users["alice"].reserved_bytes) == (300, 50)
    assert storage.deleted == []


async def test_a_folder_is_404(service: FileService, db: FakeSession) -> None:
    folder = Node(
        id=uuid.uuid4(),
        owner_id="alice",
        kind=NodeKind.FOLDER,
        name="d",
        size=0,
        status=NodeStatus.READY,
        created_at=NOW,
    )
    db.nodes[folder.id] = folder

    exc = await problem(service.delete("alice", folder.id))

    assert isinstance(exc, NotFoundError)
    assert folder.deleted_at is None


async def test_used_bytes_never_go_negative(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    db.users["alice"].used_bytes = 40  # counters out of step with the node
    file_id = add_file(db, storage, size=100)

    await service.delete("alice", file_id)

    assert db.users["alice"].used_bytes == 0


async def test_a_storage_failure_after_the_commit_still_deletes_the_file(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    storage.error = "EndpointConnectionError"

    await service.delete("alice", file_id)  # the object is orphaned, the file is gone

    assert db.nodes[file_id].deleted_at == NOW
    assert db.users["alice"].used_bytes == 200
    assert await service.list_files("alice") == []


async def test_delete_without_storage_is_503_and_changes_nothing(
    db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)

    exc = await problem(FileService(db).delete("alice", file_id))  # type: ignore[arg-type]

    assert isinstance(exc, UnavailableError)
    assert db.nodes[file_id].deleted_at is None


# ---------------------------------------------------------------- download (DRO-80)


async def test_download_signs_a_get_for_5_minutes_under_the_original_name(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    db.nodes[file_id].name = "Отчёт 2026 «финал».pdf"

    link = await service.download("alice", file_id)

    key = object_key("alice", file_id)
    assert link.url == f"https://storage.test/{key}?get-sig"
    assert link.expires_at == NOW + timedelta(minutes=5)
    assert storage.presigned_gets == [(key, "Отчёт 2026 «финал».pdf", timedelta(minutes=5))]
    assert db.commits == 1  # the use of the hourly limit, nothing else


async def test_600_downloads_an_hour_for_each_account(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    mine, theirs = add_file(db, storage), add_file(db, storage, owner="bob")
    for _ in range(600):
        await service.download("alice", mine)

    exc = await problem(service.download("alice", mine))

    assert isinstance(exc, RateLimitedError)
    assert exc.retry_after_s > 0
    assert len(storage.presigned_gets) == 600
    await service.download("bob", theirs)


async def test_download_of_another_users_file_is_404_like_an_unknown_id(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    theirs = await problem(service.download("alice", add_file(db, storage, owner="bob")))
    unknown = await problem(service.download("alice", uuid.uuid4()))

    assert (type(theirs), theirs.detail) == (type(unknown), unknown.detail)
    assert (type(theirs), theirs.detail) == (NotFoundError, "File not found.")
    assert storage.presigned_gets == []


async def test_download_of_a_pending_upload_is_404(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage, status=NodeStatus.PENDING)

    exc = await problem(service.download("alice", file_id))

    assert (type(exc), exc.detail) == (NotFoundError, "File not found.")
    assert storage.presigned_gets == []


async def test_download_of_a_deleted_file_is_404(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    await service.delete("alice", file_id)

    exc = await problem(service.download("alice", file_id))

    assert (type(exc), exc.detail) == (NotFoundError, "File not found.")


async def test_download_of_a_trashed_file_is_404(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    db.nodes[file_id].trashed_at = NOW

    exc = await problem(service.download("alice", file_id))

    assert isinstance(exc, NotFoundError)


async def test_download_of_a_folder_is_404(service: FileService, db: FakeSession) -> None:
    folder = Node(
        id=uuid.uuid4(),
        owner_id="alice",
        kind=NodeKind.FOLDER,
        name="d",
        size=0,
        status=NodeStatus.READY,
        created_at=NOW,
    )
    db.nodes[folder.id] = folder

    exc = await problem(service.download("alice", folder.id))

    assert isinstance(exc, NotFoundError)


async def test_download_without_storage_is_503(db: FakeSession, storage: FakeStorage) -> None:
    file_id = add_file(db, storage)

    exc = await problem(FileService(db).download("alice", file_id))  # type: ignore[arg-type]

    assert isinstance(exc, UnavailableError)


# ---------------------------------------------------------------- preview (DRO-106)


@pytest.mark.parametrize(
    ("name", "declared", "shown_as"),
    [
        ("photo.JPG", None, "image/jpeg"),
        ("photo.png", "text/html", "image/png"),
        ("a.pdf", "application/octet-stream", "application/pdf"),
        ("no extension", "image/webp", "image/webp"),
        ("no extension", "image/svg+xml", None),
        ("no extension", "text/html", None),
        ("no extension", None, None),
        ("logo.svg", "image/png", None),
        ("page.html", "application/pdf", None),
        ("photo.png.html", "image/png", None),
        ("trailing.", "image/png", None),
        ("notes.txt", "text/plain", None),
    ],
)
def test_only_listed_kinds_are_shown_whatever_the_upload_said(
    name: str, declared: str | None, shown_as: str | None
) -> None:
    assert preview_type(name, declared) == shown_as


async def test_preview_links_to_the_file_for_five_minutes(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = add_file(db, storage)
    db.nodes[file_id].name = "a.pdf"

    link = await service.preview("alice", file_id)

    key = object_key("alice", file_id)
    assert link.url == f"https://storage.test/{key}?as=application/pdf"
    assert link.expires_at == NOW + FILE_URL_TTL


async def test_previews_and_downloads_share_the_600_an_hour(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    picture, sheet = add_file(db, storage), add_file(db, storage)
    db.nodes[picture].name, db.nodes[sheet].name = "sea.png", "a.csv"
    for _ in range(300):
        await service.download("alice", picture)
        await service.preview("alice", picture)
        # A refused preview does not count.
        assert isinstance(await problem(service.preview("alice", sheet)), NoPreviewError)

    assert isinstance(await problem(service.preview("alice", picture)), RateLimitedError)
    assert isinstance(await problem(service.download("alice", picture)), RateLimitedError)


async def test_preview_of_another_kind_is_415(
    service: FileService, db: FakeSession, storage: FakeStorage
) -> None:
    text_file = add_file(db, storage)

    assert isinstance(await problem(service.preview("alice", text_file)), NoPreviewError)


@pytest.mark.parametrize(
    ("owner", "status"), [("bob", NodeStatus.READY), ("alice", NodeStatus.PENDING)]
)
async def test_preview_of_a_foreign_or_unfinished_file_is_404(
    service: FileService,
    db: FakeSession,
    storage: FakeStorage,
    owner: str,
    status: NodeStatus,
) -> None:
    file_id = add_file(db, storage, owner=owner, status=status)
    error = await problem(service.preview("alice", file_id))
    assert (type(error), error.detail) == (NotFoundError, "File not found.")
