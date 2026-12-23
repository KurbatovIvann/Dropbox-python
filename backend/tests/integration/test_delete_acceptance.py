"""Acceptance tests for DRO-61 (delete a user's own file), written by QA from the spec.

Each test maps to a "Done when" criterion of DRO-61 and runs the real stack: HTTP through the
app, a real Neon-style token, Postgres and MinIO. Needs DBX_INTEGRATION=1 (see conftest.py).
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import boto3
import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.repositories.models import Node, User
from dbx.repositories.storage import S3Storage, StorageError
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

PROBLEM_JSON = "application/problem+json"
BODY = b"bytes to delete"
OTHER = b"a second, longer file that stays"


# ---------------------------------------------------------------- fixtures and helpers


@pytest.fixture
def neon(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    session: AsyncSession,
    storage_settings: Settings,
) -> FakeNeonAuth:
    fake = FakeNeonAuth()
    verifier = fake.verifier()
    get: Callable[[str, str, str], TokenVerifier] = lambda *_: verifier  # noqa: E731
    monkeypatch.setattr(deps, "get_verifier", get)
    settings = storage_settings.model_copy(
        update={
            "auth_jwks_url": JWKS_URL,
            "auth_issuer": ISSUER,
            "auth_audience": AUDIENCE,
            "allowed_emails": "alice@example.com,bob@example.com",
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return fake


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """The browser's side: the PUT to the presigned URL."""
    async with httpx.AsyncClient() as client:
        yield client


class Bucket:
    """Direct access to the test bucket, behind the API's back."""

    def __init__(self, settings: Settings) -> None:
        self.name = settings.storage_bucket
        self._s3 = boto3.client(
            "s3",
            endpoint_url=settings.storage_endpoint_url,
            aws_access_key_id=settings.storage_access_key_id,
            aws_secret_access_key=settings.storage_secret_access_key.get_secret_value(),
            region_name=settings.storage_region,
        )

    def has(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.name, Key=key)
        except self._s3.exceptions.ClientError:
            return False
        return True


@pytest.fixture
def bucket(storage_settings: Settings) -> Bucket:
    return Bucket(storage_settings)


def auth(neon: FakeNeonAuth, who: str) -> dict[str, str]:
    token = neon.token(sub=f"sub-{who}", email=f"{who}@example.com")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def alice(neon: FakeNeonAuth) -> dict[str, str]:
    return auth(neon, "alice")


def key_of(who: str, file_id: str) -> str:
    return f"users/sub-{who}/{file_id}"


async def start(client: AsyncClient, headers: dict[str, str], body: bytes) -> dict[str, Any]:
    started = await client.post(
        "/api/v1/uploads",
        json={"name": f"f-{uuid.uuid4().hex[:6]}.txt", "size": len(body)},
        headers=headers,
    )
    assert started.status_code == 201, started.text
    ticket: dict[str, Any] = started.json()
    return ticket


async def put(http: httpx.AsyncClient, ticket: dict[str, Any], body: bytes) -> None:
    response = await http.put(ticket["upload_url"], content=body, headers=ticket["headers"])
    assert response.status_code == 200, response.text


async def ready_file(
    client: AsyncClient, http: httpx.AsyncClient, headers: dict[str, str], body: bytes = BODY
) -> str:
    """Start, PUT the bytes, complete: a `ready` file; returns its id."""
    ticket = await start(client, headers, body)
    await put(http, ticket, body)
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    assert done.status_code == 200, done.text
    file_id: str = ticket["file_id"]
    return file_id


async def user_row(session: AsyncSession, who: str) -> User:
    session.expire_all()
    user = await session.get(User, f"sub-{who}")
    assert user is not None
    await session.refresh(user)
    return user


async def node_row(session: AsyncSession, file_id: str) -> Node:
    session.expire_all()
    node = await session.get(Node, uuid.UUID(file_id))
    assert node is not None
    await session.refresh(node)
    return node


async def listed_ids(client: AsyncClient, headers: dict[str, str]) -> list[str]:
    response = await client.get("/api/v1/files", headers=headers)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def assert_not_found(response: httpx.Response) -> None:
    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["status"] == 404
    assert "title" in body


async def snapshot(session: AsyncSession, who: str) -> tuple[int, int]:
    user = await user_row(session, who)
    return user.used_bytes, user.reserved_bytes


# ---------------------------------------------------------------- AC1: delete a ready file


async def test_ac1_delete_answers_204_removes_object_listing_and_used_bytes(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    doomed = await ready_file(client, http, alice, BODY)
    kept = await ready_file(client, http, alice, OTHER)
    assert (await user_row(session, "alice")).used_bytes == len(BODY) + len(OTHER)
    assert bucket.has(key_of("alice", doomed))

    response = await client.delete(f"/api/v1/files/{doomed}", headers=alice)

    assert response.status_code == 204, response.text
    assert response.content == b""
    assert not bucket.has(key_of("alice", doomed))
    assert bucket.has(key_of("alice", kept))
    assert await listed_ids(client, alice) == [kept]
    user = await user_row(session, "alice")
    assert (user.used_bytes, user.reserved_bytes) == (len(OTHER), 0)
    node = await node_row(session, doomed)
    assert node.deleted_at is not None


@pytest.fixture
def broken_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every storage DELETE fails (uploads and complete never call it)."""

    async def broken(self: S3Storage, key: str) -> None:
        raise StorageError("storage is down")

    monkeypatch.setattr(S3Storage, "delete", broken)


@pytest.mark.usefixtures("broken_delete")
async def test_ac1_row_and_counter_change_together_even_if_the_object_delete_fails(
    client: AsyncClient,
    alice: dict[str, str],
    http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    """The DB change is one committed unit; storage trouble after it never half-applies it."""
    file_id = await ready_file(client, http, alice)

    response = await client.delete(f"/api/v1/files/{file_id}", headers=alice)

    assert response.status_code == 204, response.text
    assert (await node_row(session, file_id)).deleted_at is not None
    assert (await user_row(session, "alice")).used_bytes == 0
    assert await listed_ids(client, alice) == []
    # The accepted gap (DRO-61 Agent notes): the object is orphaned, not lost silently.
    assert bucket.has(key_of("alice", file_id))


async def test_ac1_concurrent_deletes_subtract_the_size_once(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    file_id = await ready_file(client, http, alice, BODY)
    await ready_file(client, http, alice, OTHER)

    responses = await asyncio.gather(
        *(client.delete(f"/api/v1/files/{file_id}", headers=alice) for _ in range(4))
    )

    codes = sorted(r.status_code for r in responses)
    assert codes == [204, 404, 404, 404], [r.text for r in responses]
    assert (await user_row(session, "alice")).used_bytes == len(OTHER)


# ---------------------------------------------------------------- AC2: not yours, or unknown


async def test_ac2_another_users_file_is_404_problem_json_and_nothing_changes(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    file_id = await ready_file(client, http, alice)
    await ready_file(client, http, bob, OTHER)
    alice_before = await snapshot(session, "alice")
    bob_before = await snapshot(session, "bob")

    response = await client.delete(f"/api/v1/files/{file_id}", headers=bob)

    assert_not_found(response)
    assert bucket.has(key_of("alice", file_id))
    assert await listed_ids(client, alice) == [file_id]
    assert (await node_row(session, file_id)).deleted_at is None
    assert await snapshot(session, "alice") == alice_before
    assert await snapshot(session, "bob") == bob_before


async def test_ac2_unknown_id_is_404_problem_json_and_nothing_changes(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    file_id = await ready_file(client, http, alice)
    before = await snapshot(session, "alice")

    response = await client.delete(f"/api/v1/files/{uuid.uuid4()}", headers=alice)

    assert_not_found(response)
    assert bucket.has(key_of("alice", file_id))
    assert await listed_ids(client, alice) == [file_id]
    assert await snapshot(session, "alice") == before


async def test_ac2_no_existence_leak_between_foreign_and_unknown_ids(
    client: AsyncClient, neon: FakeNeonAuth, http: httpx.AsyncClient
) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    file_id = await ready_file(client, http, alice)

    foreign = await client.delete(f"/api/v1/files/{file_id}", headers=bob)
    unknown = await client.delete(f"/api/v1/files/{uuid.uuid4()}", headers=bob)

    assert_not_found(foreign)
    assert_not_found(unknown)
    fields = ("type", "title", "status", "detail")
    assert {k: foreign.json().get(k) for k in fields} == {k: unknown.json().get(k) for k in fields}
    assert set(foreign.json()) == set(unknown.json())
    # Any other field may only echo the caller's own request (e.g. `instance` = the path).
    for k in set(foreign.json()) - set(fields):
        assert foreign.json()[k] == str(foreign.request.url.path), k
        assert unknown.json()[k] == str(unknown.request.url.path), k


# ---------------------------------------------------------------- AC3: pending upload


async def test_ac3_pending_upload_is_404_and_its_reservation_stays_with_the_upload_flow(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    ticket = await start(client, alice, BODY)
    await put(http, ticket, BODY)  # bytes are in the bucket, but complete was not called
    file_id = ticket["file_id"]
    before = await snapshot(session, "alice")
    assert before == (0, len(BODY))

    response = await client.delete(f"/api/v1/files/{file_id}", headers=alice)

    assert_not_found(response)  # the PR chose 404 (not 409)
    assert await snapshot(session, "alice") == before
    node = await node_row(session, file_id)
    assert (node.status.value, node.deleted_at) == ("pending", None)
    assert bucket.has(key_of("alice", file_id))
    # The reservation is still the upload flow's: complete still turns it into a file.
    done = await client.post(f"/api/v1/uploads/{file_id}/complete", headers=alice)
    assert done.status_code == 200, done.text
    assert await snapshot(session, "alice") == (len(BODY), 0)


def test_ac3_the_pending_choice_is_documented_in_the_openapi_schema(app: FastAPI) -> None:
    operation = app.openapi()["paths"]["/api/v1/files/{file_id}"]["delete"]

    assert "204" in operation["responses"]
    assert "404" in operation["responses"]
    assert "pending" in operation["description"].lower()


# ---------------------------------------------------------------- AC4: repeats and counters


async def test_ac4_repeated_delete_is_404_and_changes_nothing(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    file_id = await ready_file(client, http, alice, BODY)
    await ready_file(client, http, alice, OTHER)

    first = await client.delete(f"/api/v1/files/{file_id}", headers=alice)
    after_first = await snapshot(session, "alice")
    second = await client.delete(f"/api/v1/files/{file_id}", headers=alice)

    assert first.status_code == 204
    assert_not_found(second)
    assert await snapshot(session, "alice") == after_first == (len(OTHER), 0)


async def test_ac4_counters_never_go_negative_even_when_they_drifted(
    client: AsyncClient,
    neon: FakeNeonAuth,
    http: httpx.AsyncClient,
    session: AsyncSession,
) -> None:
    alice = auth(neon, "alice")
    file_id = await ready_file(client, http, alice, OTHER)
    # Simulate drift: the counter is below the file's size.
    await session.execute(update(User).where(User.id == "sub-alice").values(used_bytes=1))
    await session.commit()

    response = await client.delete(f"/api/v1/files/{file_id}", headers=alice)
    again = await client.delete(f"/api/v1/files/{file_id}", headers=alice)

    assert response.status_code == 204, response.text
    assert_not_found(again)
    used, reserved = await snapshot(session, "alice")
    assert used == 0
    assert reserved == 0
