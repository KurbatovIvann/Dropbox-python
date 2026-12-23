"""DRO-118 acceptance: cancelling an upload, over HTTP, against real Postgres and MinIO."""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.repositories.models import Node, NodeStatus, User
from dbx.services.upload_sweep import build_upload_sweeper
from dbx.services.uploads import UPLOAD_URL_TTL
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import (
    BODY,
    Bucket,
    auth,
    neon,
    start,
    storage_http,
)

__all__ = ["neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

RACES = 15


async def counters(session: AsyncSession) -> tuple[int, int]:
    session.expire_all()
    user = (await session.scalars(select(User).where(User.id == "sub-alice"))).one()
    result = user.used_bytes, user.reserved_bytes
    await session.commit()
    return result


async def age(session: AsyncSession, file_id: str, by: timedelta) -> None:
    await session.execute(
        update(Node).where(Node.id == uuid.UUID(file_id)).values(created_at=datetime.now(UTC) - by)
    )
    await session.commit()


async def test_a_put_after_the_cancel_is_removed_and_the_quota_comes_back(
    client: AsyncClient,
    neon: FakeNeonAuth,
    session: AsyncSession,
    storage_settings: Settings,
    storage_http: httpx.AsyncClient,
) -> None:
    alice = auth(neon)
    ticket = await start(client, alice, len(BODY))
    url = f"/api/v1/uploads/{ticket['file_id']}"
    assert (await client.delete(url, headers=auth(neon, "bob"))).status_code == 404
    assert (await client.delete(url, headers=alice)).status_code == 204

    # The signed URL outlives the cancel, so the bytes must stay reserved.
    put = await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    assert put.status_code == 200
    await age(session, ticket["file_id"], UPLOAD_URL_TTL)
    await build_upload_sweeper(storage_settings, session).run()
    assert await counters(session) == (0, len(BODY))

    await age(session, ticket["file_id"], UPLOAD_URL_TTL + timedelta(minutes=2))
    await build_upload_sweeper(storage_settings, session).run()
    assert await counters(session) == (0, 0)
    assert not Bucket(storage_settings).has(f"users/sub-alice/{ticket['file_id']}")
    assert (await client.get("/api/v1/files", headers=alice)).json()["items"] == []


async def test_a_cancel_that_races_complete_leaves_one_winner_and_right_counters(
    client: AsyncClient,
    neon: FakeNeonAuth,
    session: AsyncSession,
    storage_http: httpx.AsyncClient,
) -> None:
    alice = auth(neon)
    ready = 0
    for _ in range(RACES):
        ticket = await start(client, alice, len(BODY))
        await storage_http.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
        url = f"/api/v1/uploads/{ticket['file_id']}"
        cancelled, completed = await asyncio.gather(
            client.delete(url, headers=alice), client.post(f"{url}/complete", headers=alice)
        )
        assert (cancelled.status_code, completed.status_code) in {
            (204, 404),
            (204, 409),
            (409, 200),
        }
        ready += completed.status_code == 200

    assert await counters(session) == (ready * len(BODY), (RACES - ready) * len(BODY))
    nodes = (await session.scalars(select(Node))).all()
    assert sum(n.status == NodeStatus.READY and n.deleted_at is None for n in nodes) == ready


async def test_two_sweeps_at_once_release_a_cancelled_upload_only_once(
    client: AsyncClient,
    neon: FakeNeonAuth,
    session: AsyncSession,
    storage_settings: Settings,
) -> None:
    alice = auth(neon)
    await start(client, alice, 7)  # still running: keeps its reservation
    for _ in range(5):
        ticket = await start(client, alice, len(BODY))
        await client.delete(f"/api/v1/uploads/{ticket['file_id']}", headers=alice)
        await age(session, ticket["file_id"], timedelta(minutes=20))

    factory = async_sessionmaker(session.bind, expire_on_commit=False)
    async with factory() as one, factory() as two:
        reports = await asyncio.gather(
            build_upload_sweeper(storage_settings, one).run(),
            build_upload_sweeper(storage_settings, two).run(),
        )

    assert sum(report.released for report in reports) == 5
    assert sum(report.failed for report in reports) == 0
    assert await counters(session) == (0, 7)
