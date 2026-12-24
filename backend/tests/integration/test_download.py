"""DRO-80: the presigned download link against real Postgres and MinIO."""

import os
import uuid
from typing import Any

import httpx
import pytest
from httpx import AsyncClient

from dbx.repositories.storage import content_disposition
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import BODY, auth, neon, storage_http

__all__ = ["neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

NAME = "Отчёт «v2» (final).txt"


async def uploaded(
    client: AsyncClient, http: httpx.AsyncClient, headers: dict[str, str], name: str = NAME
) -> str:
    started = await client.post(
        "/api/v1/uploads",
        json={"name": name, "size": len(BODY), "content_type": "text/plain"},
        headers=headers,
    )
    assert started.status_code == 201, started.text
    ticket: dict[str, Any] = started.json()
    put = await http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    assert put.status_code == 200, put.text
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=headers)
    assert done.status_code == 200, done.text
    file_id: str = ticket["file_id"]
    return file_id


async def test_the_signed_url_downloads_the_bytes_as_an_attachment_with_the_name(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice = auth(neon)
    file_id = await uploaded(client, storage_http, alice)

    response = await client.get(f"/api/v1/files/{file_id}/download", headers=alice)
    assert response.status_code == 200, response.text
    fetched = await storage_http.get(response.json()["url"])

    assert fetched.status_code == 200, fetched.text
    assert fetched.content == BODY
    assert fetched.headers["content-disposition"] == content_disposition(NAME)


async def test_another_users_and_unknown_ids_are_404_alike(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    file_id = await uploaded(client, storage_http, auth(neon), name="a.txt")
    bob = auth(neon, "bob")

    theirs = await client.get(f"/api/v1/files/{file_id}/download", headers=bob)
    unknown = await client.get(f"/api/v1/files/{uuid.uuid4()}/download", headers=bob)

    assert theirs.status_code == unknown.status_code == 404
    assert theirs.json()["detail"] == unknown.json()["detail"]
    assert theirs.headers["content-type"] == "application/problem+json"
