"""Acceptance tests for DRO-80 (download a user's own file), written by QA from the spec.

Each test maps to a "Done when" criterion of DRO-80 and runs the real stack: HTTP through the
app, a real Neon-style token, Postgres and MinIO; the "browser" is a plain HTTP client that
follows the signed URL. Needs DBX_INTEGRATION=1 (see conftest.py).
"""

import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit

import httpx
import pytest
from httpx import AsyncClient

from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import auth, neon, storage_http

__all__ = ["neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

PROBLEM_JSON = "application/problem+json"
BODY = "Привет, storage! 🎉\n".encode()
NAME = "Отчёт «итоги» 2026 (финал).txt"


async def ready_file(
    client: AsyncClient,
    http: httpx.AsyncClient,
    headers: dict[str, str],
    name: str = NAME,
    body: bytes = BODY,
) -> str:
    """Start, PUT the bytes, complete: a `ready` file; returns its id."""
    ticket = await start(client, headers, name, body)
    await put(http, ticket, body)
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    assert done.status_code == 200, done.text
    file_id: str = ticket["file_id"]
    return file_id


async def start(
    client: AsyncClient, headers: dict[str, str], name: str, body: bytes
) -> dict[str, Any]:
    started = await client.post(
        "/api/v1/uploads",
        json={"name": name, "size": len(body), "content_type": "text/plain"},
        headers=headers,
    )
    assert started.status_code == 201, started.text
    ticket: dict[str, Any] = started.json()
    return ticket


async def put(http: httpx.AsyncClient, ticket: dict[str, Any], body: bytes) -> None:
    response = await http.put(ticket["upload_url"], content=body, headers=ticket["headers"])
    assert response.status_code == 200, response.text


async def download(
    client: AsyncClient, file_id: object, headers: dict[str, str] | None = None
) -> httpx.Response:
    return await client.get(f"/api/v1/files/{file_id}/download", headers=headers or {})


def filename_star(disposition: str) -> str:
    match = re.search(r"filename\*=UTF-8''([^;\s]*)", disposition, flags=re.IGNORECASE)
    assert match, disposition
    return unquote(match.group(1), encoding="utf-8", errors="strict")


def assert_not_found(response: httpx.Response) -> None:
    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["status"] == 404
    assert body["title"]
    assert "url" not in body


# ---------------------------------------------------------------- AC1: a ready file -> link


@pytest.mark.parametrize("name", [NAME, "plain report.txt", "日本語 ファイル.txt", 'say "hi".txt'])
async def test_ac1_link_downloads_the_bytes_as_an_attachment_under_the_original_name(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient, name: str
) -> None:
    alice = auth(neon)
    file_id = await ready_file(client, storage_http, alice, name=name)

    response = await download(client, file_id, alice)

    assert response.status_code == 200, response.text
    assert set(response.json()) == {"url", "expires_at"}
    fetched = await storage_http.get(response.json()["url"])  # no token: the URL is enough
    assert fetched.status_code == 200, fetched.text
    assert fetched.content == BODY
    disposition = fetched.headers["content-disposition"]
    assert disposition.split(";")[0].strip().lower() == "attachment"
    assert filename_star(disposition) == name


async def test_ac1_link_is_valid_for_5_minutes_and_expires_at_is_utc(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice = auth(neon)
    file_id = await ready_file(client, storage_http, alice)

    before = datetime.now(UTC)
    response = await download(client, file_id, alice)
    after = datetime.now(UTC)

    raw = response.json()["expires_at"]
    expires_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    assert expires_at.utcoffset() == timedelta(0), raw
    slack = timedelta(seconds=2)
    assert before + timedelta(minutes=5) - slack <= expires_at <= after + timedelta(minutes=5)
    assert parse_qs(urlsplit(response.json()["url"]).query)["X-Amz-Expires"] == ["300"]


async def test_ac1_the_disposition_is_signed_so_the_link_cannot_be_rewritten(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice = auth(neon)
    file_id = await ready_file(client, storage_http, alice)
    url = urlsplit((await download(client, file_id, alice)).json()["url"])
    query = parse_qs(url.query)
    query["response-content-disposition"] = ["inline"]
    forged = urlunsplit(url._replace(query=urlencode(query, doseq=True)))

    fetched = await storage_http.get(forged)

    assert fetched.status_code == 403, fetched.text
    assert fetched.content != BODY


# ---------------------------------------------------------------- AC2: not a ready file of yours


async def test_ac2_another_users_pending_deleted_trashed_and_unknown_ids_are_404_alike(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice, bob = auth(neon), auth(neon, "bob")
    bobs = await ready_file(client, storage_http, bob, name="bob.txt")
    ticket = await start(client, alice, "pending.txt", BODY)
    await put(storage_http, ticket, BODY)  # bytes are stored, but complete was not called
    deleted = await ready_file(client, storage_http, alice, name="deleted.txt")
    assert (await client.delete(f"/api/v1/files/{deleted}", headers=alice)).status_code == 204
    trashed = await ready_file(client, storage_http, alice, name="trashed.txt")
    trashing = await client.post(f"/api/v1/nodes/{trashed}/trash", headers=alice)
    assert trashing.status_code == 204, trashing.text

    responses = {
        "another-users": await download(client, bobs, alice),
        "pending": await download(client, ticket["file_id"], alice),
        "deleted": await download(client, deleted, alice),
        "trashed": await download(client, trashed, alice),
        "does-not-exist": await download(client, uuid.uuid4(), alice),
    }

    for response in responses.values():
        assert_not_found(response)
    reference = responses["does-not-exist"].json()
    for case, response in responses.items():
        body = response.json()
        assert set(body) == set(reference), case
        for key in ("type", "title", "status", "detail"):
            assert body.get(key) == reference.get(key), (case, key)
        # Any other field may only echo the caller's own request (e.g. `instance` = the path).
        for key in set(body) - {"type", "title", "status", "detail"}:
            assert body[key] == str(response.request.url.path), (case, key)
    # The owner still gets their own file.
    assert (await download(client, bobs, bob)).status_code == 200


# ---------------------------------------------------------------- AC3: no or invalid token


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-jwt"}, {"Authorization": "Basic YWxpY2U6eA=="}],
    ids=["no-token", "garbage-token", "basic-scheme"],
)
async def test_ac3_no_or_invalid_token_is_401_problem_json(
    client: AsyncClient,
    neon: FakeNeonAuth,
    storage_http: httpx.AsyncClient,
    headers: dict[str, str],
) -> None:
    file_id = await ready_file(client, storage_http, auth(neon))

    response = await download(client, file_id, headers)

    assert response.status_code == 401, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["status"] == 401
    assert "url" not in response.json()


async def test_ac3_a_token_signed_by_someone_else_is_401(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    file_id = await ready_file(client, storage_http, auth(neon))
    forged = FakeNeonAuth(kid=neon.kid).token(sub="sub-alice", email="alice@example.com")

    response = await download(client, file_id, {"Authorization": f"Bearer {forged}"})

    assert response.status_code == 401, response.text
    assert response.headers["content-type"] == PROBLEM_JSON


# ---------------------------------------------------------------- AC4: the endpoint only signs


async def test_ac4_the_api_answers_with_a_link_never_with_the_bytes(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice = auth(neon)
    file_id = await ready_file(client, storage_http, alice)

    response = await client.get(
        f"/api/v1/files/{file_id}/download", headers=alice, follow_redirects=False
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert "content-disposition" not in response.headers
    assert "location" not in response.headers
    assert BODY not in response.content
    assert urlsplit(response.json()["url"]).netloc != urlsplit(str(response.url)).netloc
