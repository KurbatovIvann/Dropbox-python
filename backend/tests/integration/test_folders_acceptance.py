"""DRO-101 acceptance: folders over HTTP with real tokens, Postgres and MinIO."""

import asyncio
import os
import uuid
from collections import Counter

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node, NodeKind, NodeStatus, User
from dbx.services.nodes import MAX_NODES
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import BODY, auth, neon, storage_http

__all__ = ["neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


async def create(
    client: AsyncClient, headers: dict[str, str], name: str, parent_id: str | None = None
) -> str:
    response = await client.post(
        "/api/v1/folders", json={"name": name, "parent_id": parent_id}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def test_a_file_put_into_a_folder_is_found_there_and_only_by_its_owner(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient
) -> None:
    alice, bob = auth(neon), auth(neon, "bob")
    photos = await create(client, alice, "Photos")
    trip = await create(client, alice, "Trip", photos)
    upload = {"name": "a.txt", "size": len(BODY), "content_type": "text/plain", "parent_id": trip}
    ticket = (await client.post("/api/v1/uploads", json=upload, headers=alice)).json()
    await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    done = await client.post(f"/api/v1/uploads/{ticket['file_id']}/complete", headers=alice)
    assert done.json()["parent_id"] == trip

    root = (await client.get("/api/v1/folders/root", headers=alice)).json()
    assert [(f["name"], f["file_count"], f["size"]) for f in root["folders"]] == [
        ("Photos", 1, len(BODY))
    ]
    assert root["files"] == []
    opened = (await client.get(f"/api/v1/folders/{trip}", headers=alice)).json()
    assert [c["name"] for c in opened["breadcrumbs"]] == ["Photos", "Trip"]
    assert opened["files"] == [done.json()]

    # Bob learns nothing: a folder of Alice looks exactly like one that does not exist.
    assert (await client.get("/api/v1/folders/root")).status_code == 401
    for method, path, body in (
        ("GET", "/api/v1/folders/{}", None),
        ("POST", "/api/v1/folders", {"name": "x"}),
        ("POST", "/api/v1/uploads", {"name": "x", "size": 1}),
    ):
        answers = [
            await client.request(
                method, path.format(target), json=body and body | {"parent_id": target}, headers=bob
            )
            for target in (trip, str(uuid.uuid4()))
        ]
        assert [a.status_code for a in answers] == [404, 404]
        assert answers[0].json()["detail"] == answers[1].json()["detail"]
    assert (await client.get("/api/v1/folders/root", headers=bob)).json() == {
        "breadcrumbs": [],
        "folders": [],
        "files": [],
    }


async def test_folders_and_uploads_at_once_share_the_last_places(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    alice = auth(neon)
    parent = await create(client, alice, "Inbox")
    row = {"owner_id": "sub-alice", "kind": NodeKind.FILE, "name": "f", "status": NodeStatus.READY}
    await session.execute(insert(Node), [row] * (MAX_NODES - 1 - 3))
    await session.commit()

    responses = await asyncio.gather(
        *(
            client.post(
                "/api/v1/folders", json={"name": f"n{n}", "parent_id": parent}, headers=alice
            )
            for n in range(6)
        ),
        *(
            client.post(
                "/api/v1/uploads",
                json={"name": "u", "size": 10, "parent_id": parent},
                headers=alice,
            )
            for _ in range(6)
        ),
    )

    assert Counter(r.status_code for r in responses) == {201: 3, 409: 9}
    started = sum(r.status_code == 201 for r in responses[6:])
    user = (await session.scalars(select(User).where(User.id == "sub-alice"))).one()
    assert (user.used_bytes, user.reserved_bytes) == (0, started * 10)
