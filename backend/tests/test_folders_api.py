"""HTTP contract of /folders and of uploads into a folder, with fake repositories (DRO-101)."""

import uuid

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services.files import FileService, get_file_service
from dbx.services.folders import FolderService, get_folder_service
from dbx.services.nodes import MAX_NODES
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
    """Requests act as the user under "id" (alice unless a test changes it)."""
    use_fake_repositories(monkeypatch)
    user = {"id": "alice"}
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser(
        user["id"], f"{user['id']}@example.com"
    )
    app.dependency_overrides[get_folder_service] = lambda: FolderService(db)  # type: ignore[arg-type]
    app.dependency_overrides[get_file_service] = lambda: FileService(db)  # type: ignore[arg-type]
    app.dependency_overrides[get_upload_service] = lambda: UploadService(
        db,  # type: ignore[arg-type]
        storage,
        clock=lambda: NOW,
    )
    return user


async def create(client: AsyncClient, name: str, parent_id: str | None = None) -> str:
    response = await client.post("/api/v1/folders", json={"name": name, "parent_id": parent_id})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def upload(
    client: AsyncClient, storage: FakeStorage, name: str, parent_id: str | None = None
) -> dict[str, object]:
    started = await client.post(
        "/api/v1/uploads", json={"name": name, "size": 3, "parent_id": parent_id}
    )
    assert started.status_code == 201, started.text
    file_id = started.json()["file_id"]
    storage.objects[f"users/alice/{file_id}"] = 3
    done = await client.post(f"/api/v1/uploads/{file_id}/complete")
    assert done.status_code == 200, done.text
    body: dict[str, object] = done.json()
    return body


def add_nodes(db: FakeSession, count: int) -> None:
    for _ in range(count):
        node = Node(
            id=uuid.uuid4(),
            owner_id="alice",
            kind=NodeKind.FILE,
            name="f",
            size=0,
            status=NodeStatus.READY,
            created_at=NOW,
        )
        db.nodes[node.id] = node


async def test_a_created_folder_is_returned_and_listed(
    client: AsyncClient, db: FakeSession
) -> None:
    response = await client.post("/api/v1/folders", json={"name": "Photos"})

    assert response.status_code == 201, response.text
    folder = response.json()
    assert folder == {
        "id": folder["id"],
        "name": "Photos",
        "parent_id": None,
        "created_at": "2026-12-13T12:00:00Z",
        "file_count": 0,
        "size": 0,
    }
    root = (await client.get("/api/v1/folders/root")).json()
    assert root == {"breadcrumbs": [], "folders": [folder], "files": []}
    assert db.locks == ["user:alice"]
    assert (await client.get("/api/v1/files")).json() == {"items": []}


async def test_an_opened_folder_has_breadcrumbs_subfolders_and_files(
    client: AsyncClient, storage: FakeStorage
) -> None:
    photos = await create(client, "Photos")
    trip = await create(client, "Trip", photos)
    in_photos = await upload(client, storage, "a.jpg", photos)
    in_trip = await upload(client, storage, "b.jpg", trip)
    in_root = await upload(client, storage, "c.jpg")

    opened = (await client.get(f"/api/v1/folders/{photos}")).json()
    assert opened["breadcrumbs"] == [{"id": photos, "name": "Photos"}]
    assert [(f["id"], f["file_count"], f["size"]) for f in opened["folders"]] == [(trip, 1, 3)]
    assert opened["files"] == [in_photos]
    deeper = (await client.get(f"/api/v1/folders/{trip}")).json()
    assert [c["name"] for c in deeper["breadcrumbs"]] == ["Photos", "Trip"]
    assert (await client.get("/api/v1/folders/root")).json()["files"] == [in_root]

    listed = (await client.get("/api/v1/files")).json()["items"]
    assert {f["id"]: f["parent_id"] for f in listed} == {
        in_photos["id"]: photos,
        in_trip["id"]: trip,
        in_root["id"]: None,
    }


async def test_a_folder_name_is_taken_only_in_the_same_place(client: AsyncClient) -> None:
    photos = await create(client, "Photos")
    await create(client, "Photos", photos)

    for parent in (None, photos):
        response = await client.post(
            "/api/v1/folders", json={"name": "Photos", "parent_id": parent}
        )
        assert response.status_code == 409
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["detail"] == "A folder with this name already exists here."


async def test_a_folder_may_share_a_name_with_a_file(
    client: AsyncClient, storage: FakeStorage
) -> None:
    await upload(client, storage, "Photos")

    await create(client, "Photos")


@pytest.mark.parametrize("name", ["", "a/b", "a\nb", "n" * 256])
async def test_a_folder_name_follows_the_rules_of_file_names(
    client: AsyncClient, name: str
) -> None:
    response = await client.post("/api/v1/folders", json={"name": name})

    assert response.status_code == 422
    assert response.json()["detail"].startswith("A folder name ")


async def test_a_foreign_folder_a_file_and_an_unknown_id_are_404(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, who: dict[str, str]
) -> None:
    a_file = str((await upload(client, storage, "a.txt"))["id"])
    who["id"] = "bob"
    foreign = await create(client, "Bob's")
    who["id"] = "alice"
    before = (len(db.nodes), db.users["alice"].reserved_bytes, len(storage.presigned))

    for bad in (foreign, a_file, str(uuid.uuid4())):
        responses = [
            await client.get(f"/api/v1/folders/{bad}"),
            await client.post("/api/v1/folders", json={"name": "x", "parent_id": bad}),
            await client.post("/api/v1/uploads", json={"name": "x", "size": 1, "parent_id": bad}),
        ]
        assert [r.status_code for r in responses] == [404, 404, 404]
        assert {r.json()["detail"] for r in responses} == {"Folder not found."}
    assert (len(db.nodes), db.users["alice"].reserved_bytes, len(storage.presigned)) == before


async def test_a_folder_id_that_is_neither_root_nor_a_uuid_is_422(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/folders/top")).status_code == 422


async def test_a_full_account_takes_neither_a_folder_nor_an_upload(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, who: dict[str, str]
) -> None:
    add_nodes(db, MAX_NODES - 1)
    await create(client, "The last one")

    folder = await client.post("/api/v1/folders", json={"name": "One more"})
    file = await client.post("/api/v1/uploads", json={"name": "a", "size": 1})

    for response in (folder, file):
        assert response.status_code == 409
        assert "2,000 files and folders" in response.json()["detail"]
    assert db.users["alice"].reserved_bytes == 0
    assert storage.presigned == []
    who["id"] = "bob"  # the limit is per account
    await create(client, "Mine")


async def test_a_folder_needs_the_users_row(client: AsyncClient, who: dict[str, str]) -> None:
    who["id"] = "nobody"

    assert (await client.post("/api/v1/folders", json={"name": "x"})).status_code == 404
