"""Acceptance tests for DRO-26 (spec "Upload" and "List"), written by QA from the spec.

Each test maps to a "Done when" criterion of DRO-26 and runs the real stack: HTTP through the
app, a real Neon-style token, Postgres and MinIO. Needs DBX_INTEGRATION=1 (see conftest.py).
"""

import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.repositories.models import Node, User
from dbx.repositories.storage import S3Storage
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

MB = 1024**2
GIB = 1024**3
QUOTA = 250 * 1024**2  # of a new account (ADR-011)
PROBLEM_JSON = "application/problem+json"
BODY = b"acceptance bytes"


# ---------------------------------------------------------------- fixtures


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
def presigned(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every key the API asks storage to sign, so refusals can prove nothing was signed."""
    calls: list[str] = []
    original = S3Storage.presign_put

    def spy(self: S3Storage, key: str, **kwargs: Any) -> Any:
        calls.append(key)
        return original(self, key, **kwargs)

    monkeypatch.setattr(S3Storage, "presign_put", spy)
    return calls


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

    def put(self, key: str, body: bytes) -> None:
        self._s3.put_object(Bucket=self.name, Key=key, Body=body)

    def has(self, key: str) -> bool:
        try:
            self._s3.head_object(Bucket=self.name, Key=key)
        except self._s3.exceptions.ClientError:
            return False
        return True


@pytest.fixture
def bucket(storage_settings: Settings) -> Bucket:
    return Bucket(storage_settings)


def auth(neon: FakeNeonAuth, who: str = "alice") -> dict[str, str]:
    token = neon.token(sub=f"sub-{who}", email=f"{who}@example.com")
    return {"Authorization": f"Bearer {token}"}


async def sign_in(client: AsyncClient, headers: dict[str, str]) -> None:
    """The first authenticated request creates the users row."""
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200


async def user_row(session: AsyncSession, user_id: str) -> User:
    session.expire_all()
    user = await session.get(User, user_id)
    assert user is not None
    await session.refresh(user)
    return user


async def node_count(session: AsyncSession) -> int:
    session.expire_all()
    return len((await session.execute(select(Node.id))).all())


async def start(
    client: AsyncClient,
    headers: dict[str, str],
    *,
    name: str = "notes.txt",
    size: int = len(BODY),
    content_type: str = "text/plain",
) -> httpx.Response:
    return await client.post(
        "/api/v1/uploads",
        json={"name": name, "size": size, "content_type": content_type},
        headers=headers,
    )


async def upload(
    client: AsyncClient,
    http: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
) -> dict[str, Any]:
    """Start, PUT the exact bytes to the presigned URL, complete; return the file."""
    started = await start(client, headers, name=name)
    assert started.status_code == 201, started.text
    ticket = started.json()
    put = await http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    assert put.status_code == 200, put.text
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    assert done.status_code == 200, done.text
    file: dict[str, Any] = done.json()
    return file


def assert_problem(response: httpx.Response, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["status"] == status
    assert "title" in body
    assert "upload_url" not in body
    assert "X-Amz" not in response.text


# ---------------------------------------------------------------- AC1: start an upload


async def test_ac1_start_creates_pending_node_reserves_and_returns_a_15_minute_signed_url(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = auth(neon)
    before = datetime.now(UTC)

    response = await start(client, headers, size=1234, content_type="application/pdf")

    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"file_id", "upload_url", "headers", "expires_at"}
    file_id = uuid.UUID(body["file_id"])

    node = await session.get(Node, file_id)
    assert node is not None
    assert (node.owner_id, node.status.value, node.kind.value, node.size, node.name) == (
        "sub-alice",
        "pending",
        "file",
        1234,
        "notes.txt",
    )
    assert node.deleted_at is None
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 1234)

    query = parse_qs(urlsplit(body["upload_url"]).query)
    assert query["X-Amz-Expires"] == ["900"]
    assert "content-length" in query["X-Amz-SignedHeaders"][0].split(";")
    expires_at = datetime.fromisoformat(body["expires_at"])
    assert (
        before + timedelta(minutes=15) - timedelta(seconds=5)
        <= expires_at
        <= datetime.now(UTC) + timedelta(minutes=15) + timedelta(seconds=5)
    )


async def test_ac1_reservations_accumulate_across_pending_uploads(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = auth(neon)

    for size in (10, 20, 30):
        assert (await start(client, headers, size=size)).status_code == 201

    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 60)


# ---------------------------------------------------------------- AC2: refusals sign nothing


@pytest.mark.parametrize(
    "case",
    [
        ("big.iso", 100 * MB + 1, 413),
        ("huge.iso", 5 * GIB, 413),
        ("", 1, 422),
        ("x" * 256, 1, 422),
        ("a/b.txt", 1, 422),
        ("/", 1, 422),
        ("bell\x07.txt", 1, 422),
        ("line\nbreak.txt", 1, 422),
        ("nul\x00.txt", 1, 422),
        ("esc\x1b.txt", 1, 422),
    ],
    ids=[
        "100MiB+1",
        "5GiB",
        "empty-name",
        "256-chars",
        "slash",
        "only-slash",
        "bell",
        "newline",
        "nul",
        "escape",
    ],
)
async def test_ac2_invalid_requests_are_refused_and_nothing_is_signed_or_reserved(
    client: AsyncClient,
    neon: FakeNeonAuth,
    session: AsyncSession,
    presigned: list[str],
    case: tuple[str, int, int],
) -> None:
    name, size, status = case
    headers = auth(neon)
    await sign_in(client, headers)

    response = await start(client, headers, name=name, size=size)

    assert_problem(response, status)
    assert presigned == []
    assert await node_count(session) == 0
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 0)


async def test_ac2_limits_are_inclusive_100_mib_and_255_chars_are_allowed(
    client: AsyncClient, neon: FakeNeonAuth, presigned: list[str]
) -> None:
    headers = auth(neon)

    assert (await start(client, headers, size=100 * MB)).status_code == 201
    assert (await start(client, headers, name="x" * 255, size=1)).status_code == 201
    assert len(presigned) == 2


async def test_ac2_user_quota_counts_used_plus_reserved_plus_size(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession, presigned: list[str]
) -> None:
    headers = auth(neon)
    await sign_in(client, headers)
    await session.execute(
        update(User).where(User.id == "sub-alice").values(used_bytes=QUOTA - 100, reserved_bytes=50)
    )
    await session.commit()

    over = await start(client, headers, size=51)

    assert_problem(over, 507)
    assert presigned == []
    assert await node_count(session) == 0
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (QUOTA - 100, 50)

    exact = await start(client, headers, size=50)

    assert exact.status_code == 201, exact.text
    assert (await user_row(session, "sub-alice")).reserved_bytes == 100


async def test_ac2_default_quota_is_250_mb(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = auth(neon)
    await sign_in(client, headers)

    assert (await user_row(session, "sub-alice")).quota_bytes == QUOTA


async def test_ac2_global_cap_counts_every_users_used_and_reserved_bytes(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession, presigned: list[str]
) -> None:
    headers = auth(neon)
    await sign_in(client, headers)
    # Other users together hold 8 GiB: the service is full even though alice has quota left.
    for i in range(8):
        session.add(
            User(
                id=f"whale-{i}",
                email=f"whale{i}@example.com",
                quota_bytes=2 * GIB,
                used_bytes=GIB // 2,
                reserved_bytes=GIB // 2,
            )
        )
    await session.commit()

    response = await start(client, headers, size=1)

    assert_problem(response, 507)
    assert presigned == []
    assert await node_count(session) == 0
    assert (await user_row(session, "sub-alice")).reserved_bytes == 0


# ---------------------------------------------------------------- AC3: complete


async def test_ac3_complete_without_an_object_while_the_url_is_valid_keeps_the_reservation(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    # Spec change (security review of PR #25): while the signed PUT URL may still be used, a
    # missing object is "not finished yet", not a failed upload; releasing it would let a late
    # PUT store bytes outside the quota.
    headers = auth(neon)
    ticket = (await start(client, headers, size=500)).json()

    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    assert_problem(done, 409)
    assert done.json()["title"] == "Upload not finished"
    node = await session.get(Node, uuid.UUID(ticket["file_id"]))
    assert node is not None
    await session.refresh(node)
    assert (node.status.value, node.deleted_at) == ("pending", None)
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 500)
    listed = await client.get("/api/v1/files", headers=headers)
    assert listed.json() == {"items": []}


async def test_ac3_complete_without_an_object_after_the_url_expired_keeps_the_reservation(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    # Spec change (security and review of PR #25, fix round 2): storage checks the URL's
    # expiry when a PUT starts, so a slow PUT can still finish. The upload is cancelled but
    # its bytes stay reserved until the stale-upload sweep confirms the key is gone.
    headers = auth(neon)
    ticket = (await start(client, headers, size=500)).json()
    # Started 20 minutes ago: the 15-minute URL (plus the grace) has expired.
    await session.execute(
        update(Node)
        .where(Node.id == uuid.UUID(ticket["file_id"]))
        .values(created_at=datetime.now(UTC) - timedelta(minutes=20))
    )
    await session.commit()

    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    assert_problem(done, 409)
    assert done.json()["title"] == "Upload expired"
    node = await session.get(Node, uuid.UUID(ticket["file_id"]))
    assert node is not None
    await session.refresh(node)
    assert node.deleted_at is not None
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 500)
    listed = await client.get("/api/v1/files", headers=headers)
    assert listed.json() == {"items": []}
    again = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    assert_problem(again, 404)
    assert (await user_row(session, "sub-alice")).reserved_bytes == 500


async def test_ac3_complete_with_a_different_size_deletes_the_object_and_releases(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession, bucket: Bucket
) -> None:
    headers = auth(neon)
    ticket = (await start(client, headers, size=len(BODY))).json()
    key = f"users/sub-alice/{ticket['file_id']}"
    bucket.put(key, BODY[:-3])

    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)

    assert_problem(done, 409)
    assert not bucket.has(key)
    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (0, 0)


async def test_ac3_complete_moves_reserved_to_used_and_is_idempotent(
    client: AsyncClient,
    neon: FakeNeonAuth,
    session: AsyncSession,
) -> None:
    headers = auth(neon)
    async with httpx.AsyncClient() as http:
        file = await upload(client, http, headers, "a.txt")

    assert set(file) == {"id", "name", "size", "content_type", "created_at", "parent_id"}
    assert (file["name"], file["size"], file["content_type"]) == (
        "a.txt",
        len(BODY),
        "text/plain",
    )
    node = await session.get(Node, uuid.UUID(file["id"]))
    assert node is not None
    await session.refresh(node)
    assert node.status.value == "ready"

    for _ in range(3):
        again = await client.post(f"/api/v1/uploads/{file['id']}/complete", headers=headers)
        assert (again.status_code, again.json()) == (200, file)

    user = await user_row(session, "sub-alice")
    assert (user.used_bytes, user.reserved_bytes) == (len(BODY), 0)


# ---------------------------------------------------------------- AC4: another user's id


async def test_ac4_another_users_file_id_is_404_like_an_unknown_id(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession, bucket: Bucket
) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    ticket = (await start(client, alice, size=len(BODY))).json()
    key = f"users/sub-alice/{ticket['file_id']}"
    bucket.put(key, BODY)

    theirs = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=bob)
    unknown = await client.post(f"/api/v1/uploads/{uuid.uuid4()}/complete", headers=bob)

    assert_problem(theirs, 404)
    assert_problem(unknown, 404)
    # No existence leak: the answers match except `instance`, which echoes the request path.
    assert {k: v for k, v in theirs.json().items() if k != "instance"} == {
        k: v for k, v in unknown.json().items() if k != "instance"
    }
    # Bob's call changed nothing for alice.
    node = await session.get(Node, uuid.UUID(ticket["file_id"]))
    assert node is not None
    await session.refresh(node)
    assert (node.status.value, node.deleted_at) == ("pending", None)
    assert (await user_row(session, "sub-alice")).reserved_bytes == len(BODY)
    assert bucket.has(key)

    mine = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=alice)
    assert mine.status_code == 200, mine.text


async def test_ac4_another_users_ready_file_is_404(client: AsyncClient, neon: FakeNeonAuth) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    async with httpx.AsyncClient() as http:
        file = await upload(client, http, alice, "private.txt")

    response = await client.post(f"/api/v1/uploads/{file['id']}/complete", headers=bob)

    assert_problem(response, 404)
    assert "private.txt" not in response.text


# ---------------------------------------------------------------- AC5: list


async def test_ac5_list_shows_only_the_callers_ready_live_files_newest_first(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    alice, bob = auth(neon, "alice"), auth(neon, "bob")
    async with httpx.AsyncClient() as http:
        oldest = await upload(client, http, alice, "oldest.txt")
        newest = await upload(client, http, alice, "newest.txt")
        middle = await upload(client, http, alice, "middle.txt")
        deleted = await upload(client, http, alice, "deleted.txt")
        bobs = await upload(client, http, bob, "bobs.txt")
    pending = (await start(client, alice, name="pending.txt")).json()

    base = datetime(2026, 1, 1, tzinfo=UTC)
    for file, offset in ((oldest, 0), (middle, 1), (newest, 2), (deleted, 3), (bobs, 4)):
        await session.execute(
            update(Node)
            .where(Node.id == uuid.UUID(file["id"]))
            .values(created_at=base + timedelta(hours=offset))
        )
    await session.execute(
        update(Node)
        .where(Node.id == uuid.UUID(pending["file_id"]))
        .values(created_at=base + timedelta(hours=10))
    )
    await session.execute(
        update(Node).where(Node.id == uuid.UUID(deleted["id"])).values(deleted_at=base)
    )
    await session.commit()

    alice_list = await client.get("/api/v1/files", headers=alice)
    bob_list = await client.get("/api/v1/files", headers=bob)

    assert alice_list.status_code == 200
    items = alice_list.json()["items"]
    assert [f["name"] for f in items] == ["newest.txt", "middle.txt", "oldest.txt"]
    for item in items:
        assert set(item) == {"id", "name", "size", "content_type", "created_at", "parent_id"}
        assert item["size"] == len(BODY)
    assert items[0]["created_at"].startswith("2026-01-01T02:00:00")
    assert [f["name"] for f in bob_list.json()["items"]] == ["bobs.txt"]


async def test_ac5_list_for_a_new_user_is_empty(client: AsyncClient, neon: FakeNeonAuth) -> None:
    response = await client.get("/api/v1/files", headers=auth(neon, "bob"))

    assert (response.status_code, response.json()) == (200, {"items": []})


# ---------------------------------------------------------------- AC6: object key


async def test_ac6_object_key_is_users_user_id_file_id_and_never_the_file_name(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession, presigned: list[str]
) -> None:
    headers = auth(neon)
    name = "Secret Plan 2027 (final).pdf"

    response = await start(client, headers, name=name, size=7)

    assert response.status_code == 201, response.text
    file_id = response.json()["file_id"]
    expected = f"users/sub-alice/{file_id}"
    assert presigned == [expected]
    node = await session.get(Node, uuid.UUID(file_id))
    assert node is not None
    assert node.storage_key == expected
    url_path = urlsplit(response.json()["upload_url"]).path
    assert url_path.endswith(f"/{expected}")
    for fragment in ("Secret", "Plan", "final", ".pdf"):
        assert fragment not in response.json()["upload_url"]
