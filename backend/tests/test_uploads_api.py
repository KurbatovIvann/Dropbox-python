"""HTTP contract of /uploads and /files with a fake user, repositories and storage (DRO-26)."""

import uuid
from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr

from dbx.api import deps
from dbx.core.config import Settings, get_settings
from dbx.services.files import FileService, get_file_service, get_file_service_with_storage
from dbx.services.uploads import MAX_FILE_BYTES, UploadService, get_upload_service
from dbx.services.users import CurrentUser
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage

UNREACHABLE_DB = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"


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
def signed_in(
    app: FastAPI, db: FakeSession, storage: FakeStorage, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Requests act as the user named in the X-Test-User header (default alice)."""
    use_fake_repositories(monkeypatch)
    who = {"id": "alice"}
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser(
        who["id"], f"{who['id']}@example.com"
    )
    app.dependency_overrides[get_upload_service] = lambda: UploadService(
        db,  # type: ignore[arg-type]
        storage,
        clock=lambda: NOW,
    )
    app.dependency_overrides[get_file_service] = lambda: FileService(db)  # type: ignore[arg-type]
    return who


@pytest.mark.usefixtures("signed_in")
async def test_post_uploads_returns_201_with_a_signed_url(
    client: AsyncClient, db: FakeSession
) -> None:
    response = await client.post(
        "/api/v1/uploads", json={"name": "a.txt", "size": 3, "content_type": "text/plain"}
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"file_id", "upload_url", "headers", "expires_at"}
    file_id = uuid.UUID(body["file_id"])
    assert body["upload_url"].startswith(f"https://storage.test/users/alice/{file_id}")
    assert "a.txt" not in body["upload_url"]
    assert body["headers"] == {"Content-Type": "text/plain"}
    assert body["expires_at"] == "2026-12-13T12:15:00Z"
    assert db.users["alice"].reserved_bytes == 3


@pytest.mark.usefixtures("signed_in")
@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"name": "big", "size": MAX_FILE_BYTES + 1}, 413),
        ({"name": "big", "size": 2 * 1024**3}, 413),
        ({"name": "a/b", "size": 1}, 422),
        ({"name": "", "size": 1}, 422),
        ({"name": "a", "size": -1}, 422),
        ({"name": "a", "size": "1"}, 422),
        ({"name": "a"}, 422),
        ({"name": "a", "size": 1, "content_type": "nope"}, 422),
    ],
)
async def test_post_uploads_rejections_are_problem_json(
    client: AsyncClient, storage: FakeStorage, payload: dict[str, object], status: int
) -> None:
    response = await client.post("/api/v1/uploads", json=payload)

    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert storage.presigned == []


@pytest.mark.usefixtures("signed_in")
async def test_quota_exceeded_is_507(client: AsyncClient, db: FakeSession) -> None:
    db.users["alice"].used_bytes = db.users["alice"].quota_bytes

    response = await client.post("/api/v1/uploads", json={"name": "a", "size": 1})

    assert response.status_code == 507
    assert response.json()["detail"] == "Your storage quota is full."


async def test_complete_then_list(
    client: AsyncClient, storage: FakeStorage, signed_in: dict[str, str]
) -> None:
    started = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": 3})
    file_id = started.json()["file_id"]
    storage.objects[f"users/alice/{file_id}"] = 3

    signed_in["id"] = "bob"
    assert (await client.post(f"/api/v1/uploads/{file_id}/complete")).status_code == 404
    assert (await client.get("/api/v1/files")).json() == {"items": []}

    signed_in["id"] = "alice"
    done = await client.post(f"/api/v1/uploads/{file_id}/complete")
    listed = await client.get("/api/v1/files")

    file = {
        "id": file_id,
        "name": "a.txt",
        "size": 3,
        "content_type": "application/octet-stream",
        "created_at": "2026-12-13T12:00:00Z",
        "parent_id": None,
    }
    assert (done.status_code, done.json()) == (200, file)
    assert listed.json() == {"items": [file]}


@pytest.mark.usefixtures("signed_in")
async def test_complete_with_missing_object_is_409(client: AsyncClient, db: FakeSession) -> None:
    started = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": 3})

    response = await client.post(f"/api/v1/uploads/{started.json()['file_id']}/complete")

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    # The signed URL is still valid: the upload stays pending and keeps its reservation.
    assert response.json()["title"] == "Upload not finished"
    assert db.users["alice"].reserved_bytes == 3


async def test_complete_with_missing_object_after_the_url_expired_is_409_and_keeps_reserved(
    app: FastAPI,
    client: AsyncClient,
    db: FakeSession,
    storage: FakeStorage,
    signed_in: dict[str, str],
) -> None:
    started = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": 3})
    file_id = started.json()["file_id"]
    app.dependency_overrides[get_upload_service] = lambda: UploadService(
        db,  # type: ignore[arg-type]
        storage,
        clock=lambda: NOW + timedelta(hours=1),
    )

    response = await client.post(f"/api/v1/uploads/{file_id}/complete")
    again = await client.post(f"/api/v1/uploads/{file_id}/complete")
    listed = await client.get("/api/v1/files")

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Upload expired"
    assert db.nodes[uuid.UUID(file_id)].deleted_at is not None
    # Never seen, so not released: only the stale-upload sweep releases it.
    assert db.users["alice"].reserved_bytes == 3
    assert again.status_code == 404
    assert listed.json() == {"items": []}


@pytest.mark.usefixtures("signed_in")
async def test_complete_with_a_malformed_id_is_422(client: AsyncClient) -> None:
    response = await client.post("/api/v1/uploads/not-a-uuid/complete")

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/uploads"),
        ("POST", f"/api/v1/uploads/{uuid.uuid4()}/complete"),
        ("GET", "/api/v1/files"),
        ("DELETE", f"/api/v1/files/{uuid.uuid4()}"),
        ("GET", f"/api/v1/files/{uuid.uuid4()}/download"),
    ],
)
async def test_new_routes_without_a_token_are_401(
    app: FastAPI, client: AsyncClient, method: str, path: str
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=UNREACHABLE_DB
    )

    response = await client.request(method, path, json={"name": "a", "size": 1})

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"


async def test_uploads_without_storage_configuration_are_503(
    app: FastAPI, client: AsyncClient
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=UNREACHABLE_DB, storage_bucket=""
    )
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser("alice", "a@example.com")

    response = await client.post("/api/v1/uploads", json={"name": "a", "size": 1})

    assert response.status_code == 503
    assert response.json()["detail"] == "File storage is not configured."


async def test_uploads_with_a_malformed_storage_endpoint_are_503(
    app: FastAPI, client: AsyncClient
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url=UNREACHABLE_DB,
        storage_endpoint_url="not a url",
        storage_bucket="b",
        storage_access_key_id="k",
        storage_secret_access_key=SecretStr("s"),
    )
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser("alice", "a@example.com")

    response = await client.post("/api/v1/uploads", json={"name": "a", "size": 1})

    assert response.status_code == 503
    assert response.json()["detail"] == "File storage is unavailable."


def test_new_routes_are_in_the_openapi_schema(app: FastAPI) -> None:
    paths = app.openapi()["paths"]

    assert {"/api/v1/uploads", "/api/v1/uploads/{file_id}/complete", "/api/v1/files"} <= set(paths)


# ---------------------------------------------------------------- delete (DRO-61)


@pytest.fixture
def deleting(
    app: FastAPI, db: FakeSession, storage: FakeStorage, signed_in: dict[str, str]
) -> dict[str, str]:
    app.dependency_overrides[get_file_service_with_storage] = lambda: FileService(
        db,  # type: ignore[arg-type]
        storage,
        clock=lambda: NOW,
    )
    return signed_in


async def ready_file(client: AsyncClient, storage: FakeStorage, size: int = 3) -> str:
    started = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": size})
    file_id: str = started.json()["file_id"]
    storage.objects[f"users/alice/{file_id}"] = size
    assert (await client.post(f"/api/v1/uploads/{file_id}/complete")).status_code == 200
    return file_id


@pytest.mark.usefixtures("deleting")
async def test_delete_returns_204_and_the_file_leaves_the_list(
    client: AsyncClient, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await ready_file(client, storage)

    response = await client.delete(f"/api/v1/files/{file_id}")
    listed = await client.get("/api/v1/files")
    again = await client.delete(f"/api/v1/files/{file_id}")

    assert (response.status_code, response.content) == (204, b"")
    assert listed.json() == {"items": []}
    assert db.users["alice"].used_bytes == 0
    assert storage.objects == {}
    assert again.status_code == 404
    assert again.headers["content-type"] == "application/problem+json"
    assert db.users["alice"].used_bytes == 0


async def test_delete_of_another_users_file_is_404_like_an_unknown_id(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, deleting: dict[str, str]
) -> None:
    file_id = await ready_file(client, storage)

    deleting["id"] = "bob"
    theirs = await client.delete(f"/api/v1/files/{file_id}")
    unknown = await client.delete(f"/api/v1/files/{uuid.uuid4()}")

    assert theirs.status_code == unknown.status_code == 404
    same = {"type", "title", "status", "detail"}
    assert {k: theirs.json()[k] for k in same} == {k: unknown.json()[k] for k in same}
    assert theirs.headers["content-type"] == "application/problem+json"
    assert db.users["alice"].used_bytes == 3
    assert storage.deleted == []


@pytest.mark.usefixtures("deleting")
async def test_delete_of_a_pending_upload_is_404(
    client: AsyncClient, db: FakeSession, storage: FakeStorage
) -> None:
    started = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": 3})

    response = await client.delete(f"/api/v1/files/{started.json()['file_id']}")

    assert response.status_code == 404
    assert db.users["alice"].reserved_bytes == 3
    assert storage.deleted == []


@pytest.mark.usefixtures("deleting")
async def test_delete_with_a_malformed_id_is_422(client: AsyncClient) -> None:
    response = await client.delete("/api/v1/files/not-a-uuid")

    assert response.status_code == 422


async def test_delete_without_storage_configured_is_503(
    app: FastAPI, client: AsyncClient, signed_in: dict[str, str]
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=UNREACHABLE_DB
    )

    response = await client.delete(f"/api/v1/files/{uuid.uuid4()}")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"


# ---------------------------------------------------------------- download (DRO-80)


@pytest.mark.usefixtures("deleting")
async def test_download_returns_a_link_valid_for_5_minutes(
    client: AsyncClient, storage: FakeStorage
) -> None:
    file_id = await ready_file(client, storage)

    response = await client.get(f"/api/v1/files/{file_id}/download")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "url": f"https://storage.test/users/alice/{file_id}?get-sig",
        "expires_at": "2026-12-13T12:05:00Z",
    }
    assert storage.presigned_gets == [(f"users/alice/{file_id}", "a.txt", timedelta(minutes=5))]


async def test_download_of_another_users_or_a_pending_file_is_404_like_an_unknown_id(
    client: AsyncClient, storage: FakeStorage, deleting: dict[str, str]
) -> None:
    file_id = await ready_file(client, storage)
    pending = (await client.post("/api/v1/uploads", json={"name": "b", "size": 1})).json()

    mine_pending = await client.get(f"/api/v1/files/{pending['file_id']}/download")
    deleting["id"] = "bob"
    theirs = await client.get(f"/api/v1/files/{file_id}/download")
    unknown = await client.get(f"/api/v1/files/{uuid.uuid4()}/download")

    same = {"type", "title", "status", "detail"}
    bodies = [{k: r.json()[k] for k in same} for r in (mine_pending, theirs, unknown)]
    assert [r.status_code for r in (mine_pending, theirs, unknown)] == [404, 404, 404]
    assert bodies[0] == bodies[1] == bodies[2]
    assert theirs.headers["content-type"] == "application/problem+json"
    assert storage.presigned_gets == []


async def test_download_without_storage_configured_is_503(
    app: FastAPI, client: AsyncClient, signed_in: dict[str, str]
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=UNREACHABLE_DB
    )

    response = await client.get(f"/api/v1/files/{uuid.uuid4()}/download")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"


def test_download_is_in_the_openapi_schema(app: FastAPI) -> None:
    operation = app.openapi()["paths"]["/api/v1/files/{file_id}/download"]["get"]

    assert {"200", "404", "503"} <= set(operation["responses"])


# ---------------------------------------------------------------- DELETE /uploads/{id} (DRO-118)


async def start_upload(client: AsyncClient) -> str:
    response = await client.post("/api/v1/uploads", json={"name": "a.txt", "size": 3})
    return str(response.json()["file_id"])


@pytest.mark.usefixtures("signed_in")
async def test_a_cancelled_upload_cannot_be_completed_and_keeps_its_bytes_for_the_sweep(
    client: AsyncClient, db: FakeSession, storage: FakeStorage
) -> None:
    file_id = await start_upload(client)
    storage.objects[f"users/alice/{file_id}"] = 3

    assert (await client.delete(f"/api/v1/uploads/{file_id}")).status_code == 204

    assert (await client.post(f"/api/v1/uploads/{file_id}/complete")).status_code == 404
    assert (await client.delete(f"/api/v1/uploads/{file_id}")).status_code == 404
    assert db.users["alice"].reserved_bytes == 3


async def test_only_the_owner_cancels_and_only_an_unfinished_upload(
    client: AsyncClient, db: FakeSession, storage: FakeStorage, signed_in: dict[str, str]
) -> None:
    file_id = await start_upload(client)
    signed_in["id"] = "bob"
    assert (await client.delete(f"/api/v1/uploads/{file_id}")).status_code == 404
    signed_in["id"] = "alice"
    storage.objects[f"users/alice/{file_id}"] = 3
    await client.post(f"/api/v1/uploads/{file_id}/complete")

    response = await client.delete(f"/api/v1/uploads/{file_id}")

    assert response.status_code == 409
    assert db.nodes[uuid.UUID(file_id)].deleted_at is None
    assert db.users["alice"].used_bytes == 3
