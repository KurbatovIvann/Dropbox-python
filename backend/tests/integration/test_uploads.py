"""Presigned upload, complete and list against real Postgres and MinIO (DRO-26, DRO-13)."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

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
from dbx.repositories.users import UserRepository
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

BODY = b"hello, storage"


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
async def storage_http() -> AsyncIterator[httpx.AsyncClient]:
    """A real HTTP client for the browser's side: the PUT to the presigned URL."""
    async with httpx.AsyncClient() as http:
        yield http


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

    def put(self, key: str, body: bytes) -> None:
        self._s3.put_object(Bucket=self.name, Key=key, Body=body)


@pytest.fixture
def bucket(storage_settings: Settings) -> Bucket:
    return Bucket(storage_settings)


def auth(neon: FakeNeonAuth, who: str = "alice") -> dict[str, str]:
    token = neon.token(sub=f"sub-{who}", email=f"{who}@example.com")
    return {"Authorization": f"Bearer {token}"}


async def start(client: AsyncClient, headers: dict[str, str], size: int) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/uploads",
        json={"name": "hello.txt", "size": size, "content_type": "text/plain"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_exact_size_put_then_complete_and_list(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    session: AsyncSession,
) -> None:
    headers = auth(neon)
    ticket = await start(client, headers, len(BODY))

    put = await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    again = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    listed = await client.get("/api/v1/files", headers=headers)

    assert put.status_code == 200, put.text
    assert done.status_code == 200, done.text
    assert again.json() == done.json()
    assert done.json()["size"] == len(BODY)
    assert [f["id"] for f in listed.json()["items"]] == [ticket["file_id"]]
    user = await UserRepository(session).get("sub-alice")
    assert user is not None
    assert (user.used_bytes, user.reserved_bytes) == (len(BODY), 0)


async def test_complete_before_the_put_keeps_the_reservation_and_a_late_put_counts(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    session: AsyncSession,
) -> None:
    """Regression (security review of PR #25): start, complete, then a late PUT on the
    still-valid URL used to store bytes outside every quota."""
    headers = auth(neon)
    ticket = await start(client, headers, len(BODY))
    complete = f"/api/v1/uploads/{ticket['file_id']}/complete"

    early = await client.post(complete, headers=headers)
    assert early.status_code == 409
    assert early.headers["content-type"] == "application/problem+json"
    assert early.json()["title"] == "Upload not finished"
    users = UserRepository(session)
    user = await users.get("sub-alice")
    assert user is not None
    await session.refresh(user)
    assert (user.used_bytes, user.reserved_bytes) == (0, len(BODY))

    put = await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    done = await client.post(complete, headers=headers)

    assert put.status_code == 200, put.text
    assert done.status_code == 200, done.text
    await session.refresh(user)
    assert (user.used_bytes, user.reserved_bytes) == (len(BODY), 0)
    listed = await client.get("/api/v1/files", headers=headers)
    assert [f["id"] for f in listed.json()["items"]] == [ticket["file_id"]]


async def test_complete_after_the_url_window_keeps_the_reservation_for_a_slow_put(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    """Regression (security review of PR #25, trickle PoC): a PUT begun before the URL expired
    can finish after complete gave up on it; its bytes must still be inside reserved_bytes."""
    headers = auth(neon)
    ticket = await start(client, headers, len(BODY))
    file_id = uuid.UUID(ticket["file_id"])
    complete = f"/api/v1/uploads/{file_id}/complete"
    # Started 20 minutes ago as far as complete can tell: the URL window is over.
    await session.execute(
        update(Node)
        .where(Node.id == file_id)
        .values(created_at=datetime.now(UTC) - timedelta(minutes=20))
    )
    await session.commit()

    expired = await client.post(complete, headers=headers)
    # The slow PUT finishes now (the real URL is still valid, as for a PUT begun in time).
    put = await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    again = await client.post(complete, headers=headers)

    assert expired.status_code == 409
    assert expired.headers["content-type"] == "application/problem+json"
    assert expired.json()["title"] == "Upload expired"
    assert put.status_code == 200, put.text
    assert bucket.has(f"users/sub-alice/{file_id}")
    node = await session.get(Node, file_id)
    assert node is not None
    await session.refresh(node)
    assert node.deleted_at is not None
    user = await UserRepository(session).get("sub-alice")
    assert user is not None
    await session.refresh(user)
    assert (user.used_bytes, user.reserved_bytes) == (0, len(BODY))
    assert again.status_code == 404
    listed = await client.get("/api/v1/files", headers=headers)
    assert listed.json() == {"items": []}


async def test_presigned_url_signs_content_length_and_uses_an_opaque_key(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    # DRO-13 case 6 regression: without a signed Content-Length, R2 accepts any size.
    ticket = await start(client, auth(neon), len(BODY))

    url = urlsplit(ticket["upload_url"])
    query = parse_qs(url.query)
    assert "content-length" in query["X-Amz-SignedHeaders"][0].split(";")
    assert query["X-Amz-Expires"] == ["900"]
    assert url.path.endswith(f"/users/sub-alice/{ticket['file_id']}")
    assert "hello" not in ticket["upload_url"]


@pytest.mark.parametrize("body", [BODY + b"!", BODY[:-1]], ids=["bigger", "smaller"])
async def test_wrong_size_put_is_rejected_and_nothing_is_stored(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    bucket: Bucket,
    body: bytes,
) -> None:
    headers = auth(neon)
    ticket = await start(client, headers, len(BODY))
    key = f"users/sub-alice/{ticket['file_id']}"

    put = await storage_http.put(ticket["upload_url"], content=body, headers=ticket["headers"])
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    assert 400 <= put.status_code < 500
    assert not bucket.has(key)
    assert done.status_code == 409


async def test_chunked_put_is_rejected_and_nothing_is_stored(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    bucket: Bucket,
) -> None:
    # DRO-13: chunked upload is 411 on MinIO and 403 on R2; assert "4xx and nothing stored".
    ticket = await start(client, auth(neon), len(BODY))

    async def chunks() -> AsyncIterator[bytes]:
        yield BODY

    put = await storage_http.put(ticket["upload_url"], content=chunks(), headers=ticket["headers"])

    assert 400 <= put.status_code < 500
    key = f"users/sub-alice/{ticket['file_id']}"
    assert not bucket.has(key)


async def test_complete_with_a_different_stored_size_deletes_and_releases(
    client: AsyncClient,
    neon: FakeNeonAuth,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    headers = auth(neon)
    ticket = await start(client, headers, len(BODY))
    key = f"users/sub-alice/{ticket['file_id']}"
    # Written behind the API's back, as if the size check had been bypassed.
    bucket.put(key, BODY * 2)

    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    assert done.status_code == 409
    assert not bucket.has(key)
    user = await UserRepository(session).get("sub-alice")
    assert user is not None
    await session.refresh(user)
    assert (user.used_bytes, user.reserved_bytes) == (0, 0)
    listed = await client.get("/api/v1/files", headers=headers)
    assert listed.json() == {"items": []}


async def test_two_users_see_only_their_own_files(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    ticket = await start(client, alice, len(BODY))
    await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])

    bob_complete = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=bob)
    await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=alice)
    bob_list = await client.get("/api/v1/files", headers=bob)
    alice_list = await client.get("/api/v1/files", headers=alice)

    assert bob_complete.status_code == 404
    assert bob_list.json() == {"items": []}
    assert [f["id"] for f in alice_list.json()["items"]] == [ticket["file_id"]]


async def test_concurrent_reservations_never_exceed_the_quota(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = auth(neon)
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200
    await session.execute(update(User).where(User.id == "sub-alice").values(quota_bytes=10))
    await session.commit()

    responses = await asyncio.gather(
        *(
            client.post("/api/v1/uploads", json={"name": f"f{i}", "size": 4}, headers=headers)
            for i in range(6)
        )
    )

    assert sorted(r.status_code for r in responses) == [201, 201, 507, 507, 507, 507]
    user = await UserRepository(session).get("sub-alice")
    assert user is not None
    await session.refresh(user)
    assert user.reserved_bytes == 8


async def test_delete_removes_the_object_the_listing_and_the_used_bytes(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    bucket: Bucket,
    session: AsyncSession,
) -> None:
    """DRO-61: a ready file is deleted in the database and in storage; repeats are 404."""
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    ticket = await start(client, alice, len(BODY))
    key = f"users/sub-alice/{ticket['file_id']}"
    await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=alice)
    pending = await start(client, alice, 5)
    assert bucket.has(key)

    by_bob = await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=bob)
    still = bucket.has(key)
    deleted = await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=alice)
    again = await client.delete(f"/api/v1/files/{ticket['file_id']}", headers=alice)
    of_pending = await client.delete(f"/api/v1/files/{pending['file_id']}", headers=alice)
    listed = await client.get("/api/v1/files", headers=alice)

    assert by_bob.status_code == 404
    assert still
    assert deleted.status_code == 204, deleted.text
    assert not bucket.has(key)
    assert again.status_code == 404
    assert of_pending.status_code == 404
    assert listed.json() == {"items": []}
    user = await UserRepository(session).get("sub-alice")
    assert user is not None
    await session.refresh(user)
    assert (user.used_bytes, user.reserved_bytes) == (0, 5)


async def test_preview_answers_with_a_listed_type_whatever_was_uploaded(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    headers = auth(neon)
    page = b"<script>alert(1)</script>"
    started = await client.post(
        "/api/v1/uploads",
        json={"name": 'Фото, "1".png', "size": len(page), "content_type": "text/html"},
        headers=headers,
    )
    ticket = started.json()
    await storage_http.put(ticket["upload_url"], content=page, headers=ticket["headers"])
    preview = f"/api/v1/files/{ticket['file_id']}/preview"
    assert (await client.get(preview, headers=headers)).status_code == 404  # not complete yet
    await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    link = await client.get(preview, headers=headers)
    foreign = await client.get(preview, headers=auth(neon, "bob"))
    anonymous = await client.get(preview)

    assert link.status_code == 200, link.text
    shown = await storage_http.get(link.json()["url"])
    assert (shown.status_code, shown.content) == (200, page)
    assert shown.headers["content-type"] == "image/png"
    assert shown.headers["content-disposition"] == (
        "inline; filename*=UTF-8''%D0%A4%D0%BE%D1%82%D0%BE%2C%20%221%22.png"
    )
    changed = link.json()["url"].replace("image%2Fpng", "text%2Fhtml")
    assert changed != link.json()["url"]
    assert (await storage_http.get(changed)).status_code == 403
    assert (foreign.status_code, anonymous.status_code) == (404, 401)
