"""Public links over HTTP against real Postgres: every dead link, limits, reports (DRO-111)."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.repositories.models import LinkReport, Node, NodeKind, NodeStatus, ShareLink, User
from dbx.repositories.users import UserRepository
from dbx.services.links import MAX_ACTIVE_LINKS, MAX_DOWNLOADS
from dbx.services.rate_limits import NEW_LINKS, RateLimiter
from dbx.services.trash import TrashService
from dbx.services.users import CurrentUser

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

PUBLIC = "/api/v1/public/links"


class Drive:
    def __init__(self, app: FastAPI, client: AsyncClient, session: AsyncSession) -> None:
        self.app, self.client, self.session = app, client, session

    def sign_in(self, user_id: str) -> None:
        self.app.dependency_overrides[deps.current_user] = lambda: CurrentUser(user_id, "x@x.x")

    async def node(self, kind: NodeKind = NodeKind.FILE, **values: Any) -> uuid.UUID:
        defaults = {"owner_id": "alice", "name": "report.pdf", "size": 7, "content_type": "a/b"}
        node = Node(
            id=uuid.uuid4(), kind=kind, **{"status": NodeStatus.READY, **defaults, **values}
        )
        self.session.add(node)
        await self.session.commit()
        return node.id

    async def share(self, node_id: uuid.UUID, days: int = 7) -> Response:
        return await self.client.post(f"/api/v1/nodes/{node_id}/link", json={"days": days})

    async def link(self, node_id: uuid.UUID | None = None) -> dict[str, Any]:
        response = await self.share(node_id or await self.node())
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    async def set(self, link: dict[str, Any], **values: Any) -> None:
        await self.session.execute(
            update(ShareLink).where(ShareLink.id == uuid.UUID(link["id"])).values(**values)
        )
        await self.session.commit()

    async def open(self, token: str, address: str = "203.0.113.1") -> Response:
        return await self.client.get(
            f"{PUBLIC}/{token}", headers={"x-vercel-forwarded-for": address}
        )

    async def report(self, token: str, address: str) -> Response:
        return await self.client.post(
            f"{PUBLIC}/{token}/report",
            json={"reason": "malware"},
            headers={"x-vercel-forwarded-for": address},
        )

    async def listed(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = (await self.client.get("/api/v1/links")).json()["items"]
        return items


@pytest.fixture
async def drive(app: FastAPI, client: AsyncClient, session: AsyncSession) -> AsyncIterator[Drive]:
    for name in ("alice", "bob"):
        await UserRepository(session).create(name, f"{name}@example.com", email_verified=True)
    await session.commit()
    drive = Drive(app, client, session)
    drive.sign_in("alice")
    yield drive


async def test_a_link_shows_the_file_to_anybody_but_not_its_owner(drive: Drive) -> None:
    before = datetime.now(UTC)
    link = await drive.link()
    drive.app.dependency_overrides.pop(deps.current_user)  # a visitor has no account

    response = await drive.open(link["token"])

    assert response.status_code == 200
    assert response.json() == {
        "kind": "file",
        "name": "report.pdf",
        "size": 7,
        "content_type": "a/b",
        "expires_at": link["expires_at"],
    }
    assert len(link["token"]) >= 22  # 128 bits in base64
    left = datetime.fromisoformat(link["expires_at"]) - before
    assert timedelta(days=7) <= left < timedelta(days=7, minutes=1)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-robots-tag"] == "noindex"
    assert response.headers["referrer-policy"] == "no-referrer"


async def test_every_dead_link_answers_the_same_404(drive: Drive) -> None:
    now = datetime.now(UTC)
    nodes = {name: await drive.node() for name in ("trashed", "deleted")}
    links = {
        name: await drive.link(nodes.get(name))
        for name in ("expired", "off", "paused", "used up", "trashed", "deleted")
    }
    assert {(await drive.open(link["token"])).status_code for link in links.values()} == {200}

    await drive.set(links["expired"], expires_at=now)
    off = await drive.client.delete(f"/api/v1/links/{links['off']['id']}")
    assert off.status_code == 204
    await drive.set(links["paused"], paused_at=now)
    await drive.set(links["used up"], download_count=MAX_DOWNLOADS)
    await TrashService(drive.session).put("alice", nodes["trashed"])
    await drive.session.execute(
        update(Node).where(Node.id == nodes["deleted"]).values(deleted_at=now)
    )
    await drive.session.commit()

    tokens = [link["token"] for link in links.values()] + ["unknown", "a" * 500, "%00", "%D0%B9"]
    bodies = []
    for token in tokens:
        for response in (await drive.open(token), await drive.report(token, "203.0.113.1")):
            assert response.status_code == 404, token
            assert response.headers["content-type"] == "application/problem+json"
            bodies.append({k: v for k, v in response.json().items() if k != "instance"})
    assert all(body == bodies[0] for body in bodies)
    # The owner still sees the two that did not end by themselves or by their hand.
    assert {(i["id"], i["paused"], i["download_count"]) for i in await drive.listed()} == {
        (links["paused"]["id"], True, 0),
        (links["used up"]["id"], False, MAX_DOWNLOADS),
    }

    await TrashService(drive.session).restore("alice", nodes["trashed"])
    assert (await drive.open(links["trashed"]["token"])).status_code == 200


async def test_sharing_needs_a_verified_email(drive: Drive) -> None:
    file_id = await drive.node()
    await drive.session.execute(update(User).where(User.id == "alice").values(email_verified=False))
    await drive.session.commit()

    response = await drive.share(file_id)

    assert (response.status_code, response.json()["code"]) == (403, "email_not_verified")
    assert await drive.listed() == []


async def test_only_the_owner_shares_and_turns_off(drive: Drive) -> None:
    file_id = await drive.node()
    link = await drive.link(file_id)
    pending = await drive.node(status=NodeStatus.PENDING)
    folder = await drive.node(NodeKind.FOLDER, size=0, content_type=None)
    assert (await drive.share(folder)).status_code == 422
    assert (await drive.share(file_id, days=2)).status_code == 422
    for node_id in (pending, uuid.uuid4()):
        assert (await drive.share(node_id)).status_code == 404

    drive.sign_in("bob")
    assert (await drive.share(file_id)).status_code == 404
    assert (await drive.client.delete(f"/api/v1/links/{link['id']}")).status_code == 404
    assert await drive.listed() == []
    assert (await drive.open(link["token"])).status_code == 200


async def test_20_links_a_day_also_for_requests_at_once(drive: Drive) -> None:
    file_id = await drive.node()
    noon = datetime.now(UTC)
    for _ in range(NEW_LINKS.count - 2):
        await RateLimiter(drive.session, lambda: noon).use(NEW_LINKS, "alice")
    await drive.session.commit()

    responses = await asyncio.gather(*(drive.share(file_id) for _ in range(5)))

    assert sorted(r.status_code for r in responses) == [201] * 2 + [429] * 3
    assert len(await drive.listed()) == 2


async def test_50_active_links_at_most(drive: Drive) -> None:
    file_id = await drive.node()
    later = datetime.now(UTC) + timedelta(days=1)
    drive.session.add_all(
        ShareLink(node_id=file_id, token=f"t{n}", expires_at=later)
        for n in range(MAX_ACTIVE_LINKS - 1)
    )
    await drive.session.commit()

    responses = await asyncio.gather(*(drive.share(file_id) for _ in range(3)))

    assert sorted(r.status_code for r in responses) == [201, 409, 409]
    items = await drive.listed()
    assert len(items) == MAX_ACTIVE_LINKS
    await drive.client.delete(f"/api/v1/links/{items[0]['id']}")
    assert (await drive.share(file_id)).status_code == 201


async def test_reports_from_three_addresses_pause_a_link(drive: Drive) -> None:
    link = await drive.link()
    for address in ("203.0.113.1", "203.0.113.1", "203.0.113.2"):
        assert (await drive.report(link["token"], address)).status_code == 204
    assert (await drive.open(link["token"])).status_code == 200

    assert (await drive.report(link["token"], "203.0.113.3")).status_code == 204

    assert (await drive.open(link["token"])).status_code == 404
    (item,) = await drive.listed()
    assert item["paused"] is True
    reporters = (await drive.session.scalars(select(LinkReport.reporter))).all()
    assert len(reporters) == 3
    assert not any("203.0.113" in reporter for reporter in reporters)


async def test_misses_count_toward_the_limit_of_an_address(drive: Drive) -> None:
    link = await drive.link()
    await drive.open("unknown")
    await drive.session.execute(
        text("UPDATE rate_counters SET count = 600 WHERE key LIKE 'link-view-ip:%'")
    )
    await drive.session.commit()

    response = await drive.open(link["token"])

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert (await drive.open(link["token"], "203.0.113.2")).status_code == 200
