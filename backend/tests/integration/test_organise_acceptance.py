"""DRO-102 acceptance: rename and move over HTTP with real tokens and Postgres."""

import asyncio
import os
import uuid
from collections.abc import Awaitable

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import auth, neon

__all__ = ["neon"]  # fixture

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

Headers = dict[str, str]


async def create(
    client: AsyncClient, headers: Headers, name: str, parent_id: str | None = None
) -> str:
    response = await client.post(
        "/api/v1/folders", json={"name": name, "parent_id": parent_id}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def change(
    client: AsyncClient, headers: Headers, node_id: str, **body: str | None
) -> Awaitable[Response]:
    return client.patch(f"/api/v1/nodes/{node_id}", json=body, headers=headers)


async def test_nobody_changes_or_reaches_the_items_of_another_user(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    alice, bob = auth(neon), auth(neon, "bob")
    hers = await create(client, alice, "Contracts")
    his = await create(client, bob, "Inbox")
    unknown = str(uuid.uuid4())

    assert (await client.patch(f"/api/v1/nodes/{hers}", json={"name": "x"})).status_code == 401
    for body in ({"name": "x"}, {"parent_id": None}, {"parent_id": his}):
        foreign = await change(client, bob, hers, **body)
        missing = await change(client, bob, unknown, **body)
        assert (foreign.status_code, missing.status_code) == (404, 404)
        assert foreign.json()["detail"] == missing.json()["detail"]
    into_hers = await change(client, bob, his, name="moved", parent_id=hers)
    into_unknown = await change(client, bob, his, name="moved", parent_id=unknown)
    assert (into_hers.status_code, into_unknown.status_code) == (404, 404)
    assert into_hers.json()["detail"] == into_unknown.json()["detail"]

    for headers, name in ((alice, "Contracts"), (bob, "Inbox")):
        root = (await client.get("/api/v1/folders/root", headers=headers)).json()
        assert [f["name"] for f in root["folders"]] == [name]


async def test_a_ring_of_moves_at_once_leaves_every_folder_reachable(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    alice = auth(neon)
    ring = [await create(client, alice, f"f{n}") for n in range(6)]
    for _ in range(4):
        moves = [
            change(client, alice, node, parent_id=ring[(n + 1) % len(ring)])
            for n, node in enumerate(ring)
        ]
        statuses = sorted(r.status_code for r in await asyncio.gather(*moves))
        assert statuses == [200] * 5 + [409]

        session.expire_all()
        parents = {str(n.id): n.parent_id for n in await session.scalars(select(Node))}
        await session.commit()
        assert sum(parent is None for parent in parents.values()) == 1
        for node in ring:
            opened = await client.get(f"/api/v1/folders/{node}", headers=alice)
            assert opened.json()["breadcrumbs"][-1]["id"] == node
        for node in ring:
            assert (await change(client, alice, node, parent_id=None)).status_code == 200


async def test_a_create_and_a_move_at_once_cannot_make_two_folders_of_one_name(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    alice = auth(neon)
    place = await create(client, alice, "place")
    for n in range(8):
        other = await create(client, alice, f"docs {n}")
        created, moved = await asyncio.gather(
            client.post(
                "/api/v1/folders", json={"name": f"d{n}", "parent_id": place}, headers=alice
            ),
            change(client, alice, other, name=f"d{n}", parent_id=place),
        )
        assert (created.status_code, moved.status_code) in {(201, 409), (409, 200)}
