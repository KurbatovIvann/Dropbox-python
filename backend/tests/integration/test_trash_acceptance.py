"""DRO-107 acceptance: trash over HTTP with real tokens, Postgres and MinIO."""

import asyncio
import os
import uuid

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.repositories.models import Node, User
from dbx.repositories.storage import S3Storage
from dbx.services.trash_purge import PURGE_BATCH
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import BODY, Bucket, auth, bucket, neon, storage_http

__all__ = ["bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

API = "/api/v1"
SIZE = len(BODY)


class Person:
    """Somebody with a token, a browser and the API."""

    def __init__(self, client: AsyncClient, storage: httpx.AsyncClient, headers: dict[str, str]):
        self.client, self.storage, self.headers = client, storage, headers

    async def call(self, method: str, path: str, json: object = None) -> httpx.Response:
        return await self.client.request(method, API + path, json=json, headers=self.headers)

    async def folder(self, name: str, parent: str | None = None) -> str:
        response = await self.call("POST", "/folders", {"name": name, "parent_id": parent})
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    async def start(self, parent: str | None = None) -> str:
        """An upload whose bytes arrived, but that is not completed yet."""
        body = {"name": "a.txt", "size": SIZE, "parent_id": parent}
        response = await self.call("POST", "/uploads", body)
        assert response.status_code == 201, response.text
        ticket = response.json()
        await self.storage.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
        return str(ticket["file_id"])

    async def file(self, parent: str | None = None) -> str:
        file_id = await self.start(parent)
        assert (await self.call("POST", f"/uploads/{file_id}/complete")).status_code == 200
        return file_id

    async def listed(self) -> set[str]:
        return {f["id"] for f in (await self.call("GET", "/files")).json()["items"]}

    async def trash(self) -> list[str]:
        return [i["id"] for i in (await self.call("GET", "/trash")).json()["items"]]


@pytest.fixture
def alice(client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient) -> Person:
    return Person(client, storage_http, auth(neon))


@pytest.fixture
def bob(client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient) -> Person:
    return Person(client, storage_http, auth(neon, "bob"))


async def counters(session: AsyncSession, who: str = "sub-alice") -> tuple[int, int]:
    session.expire_all()
    user = (await session.scalars(select(User).where(User.id == who))).one()
    result = user.used_bytes, user.reserved_bytes
    await session.commit()
    return result


async def test_nobody_touches_the_trash_of_another_user(
    alice: Person, bob: Person, bucket: Bucket
) -> None:
    kept, trashed = await alice.file(), await alice.file()
    await bob.file()
    assert (await alice.call("POST", f"/nodes/{trashed}/trash")).status_code == 204
    unknown = str(uuid.uuid4())

    for method, path, target in (
        ("POST", "/nodes/{}/trash", kept),
        ("POST", "/nodes/{}/restore", trashed),
        ("DELETE", "/trash/{}", trashed),
    ):
        foreign = await bob.call(method, path.format(target))
        missing = await bob.call(method, path.format(unknown))
        assert (foreign.status_code, missing.status_code) == (404, 404)
        assert foreign.json()["detail"] == missing.json()["detail"]
    assert await bob.trash() == []
    assert (await bob.call("DELETE", "/trash")).json() == {"more": False}

    assert await alice.listed() == {kept}
    assert await alice.trash() == [trashed]
    assert bucket.has(f"users/sub-alice/{trashed}")


async def test_what_is_in_trash_is_gone_from_every_other_answer(
    alice: Person, session: AsyncSession
) -> None:
    folder = await alice.folder("Trip")
    inner = await alice.folder("Day 1", folder)
    file_id = await alice.file(inner)
    mine = await alice.file()

    assert (await alice.call("POST", f"/nodes/{folder}/trash")).status_code == 204

    assert await alice.listed() == {mine}
    assert (await alice.call("GET", "/folders/root")).json()["folders"] == []
    for method, path, body in (
        ("GET", f"/folders/{folder}", None),
        ("GET", f"/folders/{inner}", None),
        ("POST", "/folders", {"name": "x", "parent_id": inner}),
        ("POST", "/uploads", {"name": "x", "size": 1, "parent_id": inner}),
        ("PATCH", f"/nodes/{file_id}", {"name": "x"}),
        ("PATCH", f"/nodes/{mine}", {"parent_id": inner}),
        ("DELETE", f"/files/{file_id}", None),
        ("POST", f"/nodes/{file_id}/trash", None),
        ("POST", f"/nodes/{file_id}/restore", None),  # only the folder itself can come back
        ("DELETE", f"/trash/{file_id}", None),
    ):
        assert (await alice.call(method, path, body)).status_code == 404, (method, path)
    assert await counters(session) == (2 * SIZE, 0)


async def test_an_upload_into_a_folder_that_goes_to_trash_never_stays_visible(
    alice: Person, session: AsyncSession
) -> None:
    for n in range(10):
        folder = await alice.folder(f"f{n}")
        body = {"name": "late.txt", "size": 1, "parent_id": folder}
        await asyncio.gather(
            alice.call("POST", f"/nodes/{folder}/trash"),
            alice.call("POST", "/uploads", body),
            alice.call("POST", "/folders", {"name": "late", "parent_id": folder}),
        )

    orphans = await session.scalar(
        text(
            "SELECT count(*) FROM nodes n JOIN nodes p ON p.id = n.parent_id "
            "WHERE p.trashed_at IS NOT NULL AND n.trashed_at IS NULL AND n.deleted_at IS NULL"
        )
    )
    assert orphans == 0


async def test_a_complete_that_races_delete_forever_keeps_the_counters_right(
    alice: Person, session: AsyncSession, bucket: Bucket
) -> None:
    for n in range(10):
        folder = await alice.folder(f"f{n}")
        file_id = await alice.start(folder)
        await alice.call("POST", f"/nodes/{folder}/trash")
        before = await counters(session)

        completed, deleted = await asyncio.gather(
            alice.call("POST", f"/uploads/{file_id}/complete"),
            alice.call("DELETE", f"/trash/{folder}"),
        )

        assert deleted.json() == {"more": False}
        assert await alice.trash() == []
        # Completed first: deleted with the folder. Too late: cancelled, and the sweep's to release.
        if completed.status_code == 200:
            assert await counters(session) == (0, before[1] - SIZE)
            assert not bucket.has(f"users/sub-alice/{file_id}")
        else:
            assert completed.status_code in {404, 409}
            assert await counters(session) == before


async def test_a_big_trash_is_emptied_in_batches(
    alice: Person, session: AsyncSession, bucket: Bucket
) -> None:
    folder = await alice.folder("big")
    keep = await alice.file()
    ids = [uuid.uuid4() for _ in range(PURGE_BATCH + 5)]
    await session.execute(
        text(
            "INSERT INTO nodes (id, owner_id, parent_id, kind, name, size, status, storage_key) "
            "VALUES (:id, 'sub-alice', :parent, 'file', 'f', 1, 'ready', :key)"
        ),
        [{"id": i, "parent": uuid.UUID(folder), "key": f"users/sub-alice/{i}"} for i in ids],
    )
    await session.execute(
        text("UPDATE users SET used_bytes = used_bytes + :n WHERE id = 'sub-alice'"),
        {"n": len(ids)},
    )
    await session.commit()
    await alice.call("POST", f"/nodes/{folder}/trash")

    assert (await alice.call("DELETE", f"/trash/{folder}")).json() == {"more": True}
    assert await counters(session) == (SIZE + 5, 0)
    assert (await alice.call("POST", f"/nodes/{folder}/restore")).status_code == 409
    (item,) = (await alice.call("GET", "/trash")).json()["items"]
    assert (item["id"], item["file_count"], item["deleting"]) == (folder, 5, True)

    assert (await alice.call("DELETE", f"/trash/{folder}")).json() == {"more": False}
    assert await counters(session) == (SIZE, 0)
    assert await alice.trash() == []
    assert await alice.listed() == {keep}
    assert bucket.has(f"users/sub-alice/{keep}")


async def test_a_storage_error_leaves_the_item_in_trash_and_a_second_try_ends_it(
    alice: Person,
    session: AsyncSession,
    storage_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_id = await alice.file()
    await alice.call("POST", f"/nodes/{file_id}/trash")

    async def still_there(self: S3Storage, key: str) -> int:
        return SIZE

    with monkeypatch.context() as broken:
        broken.setattr(S3Storage, "object_size", still_there)
        response = await alice.call("DELETE", "/trash")
    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert await alice.trash() == [file_id]
    assert await counters(session) == (SIZE, 0)

    assert (await alice.call("DELETE", "/trash")).json() == {"more": False}
    assert await counters(session) == (0, 0)
    session.expire_all()
    assert (await session.scalars(select(Node.deleted_at))).one() is not None
