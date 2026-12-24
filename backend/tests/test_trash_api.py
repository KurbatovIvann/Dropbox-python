"""HTTP contract of the trash with fake repositories and storage (DRO-107)."""

import uuid

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.core.config import Settings, get_settings
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services.files import FileService, get_file_service, get_file_service_with_storage
from dbx.services.folders import FolderService, get_folder_service
from dbx.services.search import SearchService, get_search_service
from dbx.services.trash import (
    PURGE_BATCH,
    PURGE_PARALLEL,
    TrashService,
    get_trash_service,
    get_trash_service_with_storage,
)
from dbx.services.uploads import UploadService, get_upload_service
from dbx.services.users import CurrentUser
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture(autouse=True)
def who(
    app: FastAPI, db: FakeSession, storage: FakeStorage, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    use_fake_repositories(monkeypatch)
    user = {"id": "alice"}
    overrides = app.dependency_overrides
    overrides[deps.current_user] = lambda: CurrentUser(user["id"], "x@example.com")
    overrides[get_folder_service] = lambda: FolderService(db)  # type: ignore[arg-type]
    overrides[get_file_service] = lambda: FileService(db)  # type: ignore[arg-type]
    overrides[get_file_service_with_storage] = lambda: FileService(db, storage)  # type: ignore[arg-type]
    overrides[get_upload_service] = lambda: UploadService(db, storage, lambda: NOW)  # type: ignore[arg-type]
    overrides[get_search_service] = lambda: SearchService(db)  # type: ignore[arg-type]
    overrides[get_trash_service] = lambda: TrashService(db, clock=lambda: NOW)  # type: ignore[arg-type]
    overrides[get_trash_service_with_storage] = lambda: TrashService(db, storage, lambda: NOW)  # type: ignore[arg-type]
    return user


class Drive:
    """Alice's files and folders, put straight into the fake database and storage."""

    def __init__(self, db: FakeSession, storage: FakeStorage) -> None:
        self._db, self._storage = db, storage

    def folder(self, name: str, parent: Node | None = None) -> Node:
        return self._add(name, parent, NodeKind.FOLDER, 0)

    def file(self, name: str, parent: Node | None = None, size: int = 10) -> Node:
        node = self._add(name, parent, NodeKind.FILE, size)
        node.storage_key = f"users/alice/{node.id}"
        self._storage.objects[node.storage_key] = size
        self._db.users["alice"].used_bytes += size
        return node

    def _add(self, name: str, parent: Node | None, kind: NodeKind, size: int) -> Node:
        node = Node(
            id=uuid.uuid4(),
            owner_id="alice",
            parent_id=parent.id if parent else None,
            kind=kind,
            name=name,
            size=size,
            status=NodeStatus.READY,
            created_at=NOW,
        )
        self._db.nodes[node.id] = node
        return node


@pytest.fixture
def drive(db: FakeSession, storage: FakeStorage) -> Drive:
    return Drive(db, storage)


async def put(client: AsyncClient, node: Node) -> None:
    response = await client.post(f"/api/v1/nodes/{node.id}/trash")
    assert response.status_code == 204, response.text


async def trash_ids(client: AsyncClient) -> set[str]:
    return {i["id"] for i in (await client.get("/api/v1/trash")).json()["items"]}


async def test_a_trashed_folder_hides_everything_in_it_and_still_counts(
    client: AsyncClient, db: FakeSession, drive: Drive
) -> None:
    docs = drive.folder("docs")
    inner = drive.folder("inner", docs)
    file = drive.file("report.pdf", inner)

    await put(client, docs)

    assert (await client.get("/api/v1/files")).json() == {"items": []}
    assert (await client.get("/api/v1/search?q=report")).json() == {
        "folders": [],
        "items": [],
        "total": 0,
    }
    assert (await client.get("/api/v1/folders/root")).json()["folders"] == []
    assert (await client.get(f"/api/v1/folders/{inner.id}")).status_code == 404
    assert (await client.delete(f"/api/v1/files/{file.id}")).status_code == 404
    assert (await client.post(f"/api/v1/nodes/{file.id}/trash")).status_code == 404
    assert db.users["alice"].used_bytes == 10
    assert (await client.get("/api/v1/trash")).json() == {
        "items": [
            {
                "id": str(docs.id),
                "kind": "folder",
                "name": "docs",
                "parent_id": None,
                "content_type": None,
                "file_count": 1,
                "size": 10,
                "folder_name": None,
                "trashed_at": "2026-12-13T12:00:00Z",
                "delete_at": "2027-01-12T12:00:00Z",
                "deleting": False,
            }
        ]
    }


async def test_a_restore_brings_back_only_what_went_together(
    client: AsyncClient, drive: Drive
) -> None:
    docs = drive.folder("docs")
    alone, along = drive.file("alone", docs), drive.file("along", docs)
    await put(client, alone)
    await put(client, docs)

    assert (await client.post(f"/api/v1/nodes/{along.id}/restore")).status_code == 404
    response = await client.post(f"/api/v1/nodes/{docs.id}/restore")

    assert response.json() == {
        "id": str(docs.id),
        "kind": "folder",
        "name": "docs",
        "parent_id": None,
    }
    opened = (await client.get(f"/api/v1/folders/{docs.id}")).json()
    assert [f["name"] for f in opened["files"]] == ["along"]
    assert await trash_ids(client) == {str(alone.id)}


@pytest.mark.parametrize("gone", ["in trash", "deleted"])
async def test_an_item_whose_folder_is_gone_comes_back_to_the_root(
    client: AsyncClient, drive: Drive, gone: str
) -> None:
    docs = drive.folder("docs")
    file = drive.file("a.txt", docs)
    await put(client, file)
    await put(client, docs)
    if gone == "deleted":
        assert (await client.delete(f"/api/v1/trash/{docs.id}")).json() == {"more": False}
    (listed, *_) = [
        i for i in (await client.get("/api/v1/trash")).json()["items"] if i["id"] == str(file.id)
    ]
    assert listed["folder_name"] == "docs"

    restored = (await client.post(f"/api/v1/nodes/{file.id}/restore")).json()

    assert restored["parent_id"] is None


async def test_a_taken_folder_name_gets_a_number(client: AsyncClient, drive: Drive) -> None:
    long = "n" * 255
    first, second, tall = drive.folder("docs"), drive.folder("docs (2)"), drive.folder(long)
    await put(client, first)
    await put(client, tall)
    drive.folder("docs")
    drive.folder(long)

    restored = await client.post(f"/api/v1/nodes/{first.id}/restore")
    assert restored.json()["name"] == "docs (3)"
    assert second.name == "docs (2)"
    restored = await client.post(f"/api/v1/nodes/{tall.id}/restore")
    assert restored.json()["name"] == "n" * 251 + " (2)"


async def test_deleting_forever_removes_objects_and_gives_bytes_back(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, drive: Drive
) -> None:
    docs = drive.folder("docs")
    drive.file("a", docs, 1)
    drive.file("b", drive.folder("inner", docs), 2)
    single = drive.file("c", size=4)
    kept = drive.file("d", size=8)
    await put(client, docs)
    await put(client, single)

    assert (await client.delete(f"/api/v1/trash/{docs.id}")).json() == {"more": False}
    assert db.users["alice"].used_bytes == 12
    assert await trash_ids(client) == {str(single.id)}
    assert (await client.delete(f"/api/v1/trash/{docs.id}")).status_code == 404
    assert (await client.delete("/api/v1/trash")).json() == {"more": False}
    assert (await client.delete("/api/v1/trash")).json() == {"more": False}

    assert db.users["alice"].used_bytes == 8
    assert list(storage.objects) == [kept.storage_key]
    assert await trash_ids(client) == set()


async def test_a_storage_error_leaves_the_item_in_trash_for_another_try(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, drive: Drive
) -> None:
    docs = drive.folder("docs")
    drive.file("a", docs)
    await put(client, docs)
    storage.error = "down"

    response = await client.delete(f"/api/v1/trash/{docs.id}")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert db.users["alice"].used_bytes == 10
    (item,) = (await client.get("/api/v1/trash")).json()["items"]
    assert (item["id"], item["deleting"], item["size"]) == (str(docs.id), True, 10)
    # The object may be gone, whatever the error said: it can only be deleted now.
    assert (await client.post(f"/api/v1/nodes/{docs.id}/restore")).status_code == 409

    storage.error = None
    assert (await client.delete(f"/api/v1/trash/{docs.id}")).json() == {"more": False}
    assert (db.users["alice"].used_bytes, storage.objects) == (0, {})


async def test_one_bad_object_does_not_keep_the_others(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, drive: Drive
) -> None:
    files = [drive.file(f"f{n}") for n in range(PURGE_PARALLEL + 2)]
    files[0].storage_key = None  # nothing to delete: counts as gone
    for file in files:
        await put(client, file)
    stubborn = files[1].storage_key
    real_delete = storage.delete

    async def delete(key: str) -> None:
        if key != stubborn:
            await real_delete(key)

    storage.delete = delete  # type: ignore[method-assign]

    assert (await client.delete("/api/v1/trash")).status_code == 503
    assert await trash_ids(client) == {str(files[1].id)}
    assert db.users["alice"].used_bytes == 10


async def test_a_big_trash_is_emptied_in_several_calls(
    client: AsyncClient, db: FakeSession, drive: Drive
) -> None:
    docs = drive.folder("docs")
    for n in range(PURGE_BATCH + 1):
        drive.file(f"f{n}", docs, 1)
    await put(client, docs)

    assert (await client.delete("/api/v1/trash")).json() == {"more": True}
    assert db.users["alice"].used_bytes == 1
    assert await trash_ids(client) == {str(docs.id)}
    assert (await client.delete("/api/v1/trash")).json() == {"more": False}
    assert await trash_ids(client) == set()


async def test_an_upload_into_a_trashed_folder_finishes_there_or_is_cancelled_with_it(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, drive: Drive
) -> None:
    docs = drive.folder("docs")
    ids = []
    for name in ("done", "never"):
        body = {"name": name, "size": 3, "parent_id": str(docs.id)}
        ids.append((await client.post("/api/v1/uploads", json=body)).json()["file_id"])
        storage.objects[f"users/alice/{ids[-1]}"] = 3
    assert (await client.post(f"/api/v1/nodes/{ids[0]}/trash")).status_code == 404  # unfinished
    await put(client, docs)

    assert (await client.post(f"/api/v1/uploads/{ids[0]}/complete")).status_code == 200
    assert (await client.get("/api/v1/files")).json() == {"items": []}
    (item,) = (await client.get("/api/v1/trash")).json()["items"]
    assert (item["file_count"], item["size"]) == (1, 3)

    assert (await client.delete(f"/api/v1/trash/{docs.id}")).json() == {"more": False}
    assert (await client.post(f"/api/v1/uploads/{ids[1]}/complete")).status_code == 404
    user = db.users["alice"]
    assert (user.used_bytes, user.reserved_bytes) == (0, 3)  # the sweep releases the rest


async def test_somebody_elses_items_are_404(
    client: AsyncClient, drive: Drive, who: dict[str, str]
) -> None:
    file, trashed = drive.file("a"), drive.file("b")
    await put(client, trashed)
    who["id"] = "bob"

    assert (await client.post(f"/api/v1/nodes/{file.id}/trash")).status_code == 404
    assert (await client.post(f"/api/v1/nodes/{trashed.id}/restore")).status_code == 404
    assert (await client.delete(f"/api/v1/trash/{trashed.id}")).status_code == 404
    assert (await client.delete("/api/v1/trash")).json() == {"more": False}
    assert await trash_ids(client) == set()
    assert (trashed.purge_started_at, trashed.deleted_at) == (None, None)


async def test_only_deleting_needs_storage(app: FastAPI, client: AsyncClient, drive: Drive) -> None:
    del app.dependency_overrides[get_trash_service_with_storage]
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None)
    file = drive.file("a")
    await put(client, file)

    assert (await client.delete("/api/v1/trash")).status_code == 503
    assert (await client.post(f"/api/v1/nodes/{file.id}/restore")).status_code == 200
