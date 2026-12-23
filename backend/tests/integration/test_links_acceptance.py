"""DRO-111 acceptance: links to files inside folders, reports at once, and what is logged."""

import asyncio
import logging
import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.repositories.models import LinkReport, NodeKind, ShareLink
from dbx.services.trash import TrashService
from tests.integration.test_links import Drive, drive

__all__ = ["drive"]  # a fixture

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


async def _paused(session: AsyncSession, link: dict[str, Any]) -> datetime | None:
    session.expire_all()
    return await session.scalar(
        select(ShareLink.paused_at).where(ShareLink.id == uuid.UUID(link["id"]))
    )


async def test_a_link_follows_the_folder_of_its_file(drive: Drive) -> None:
    outer = await drive.node(NodeKind.FOLDER, name="Outer", size=0, content_type=None)
    inner = await drive.node(
        NodeKind.FOLDER, name="Inner", size=0, content_type=None, parent_id=outer
    )
    link = await drive.link(await drive.node(parent_id=inner))
    assert (await drive.open(link["token"])).status_code == 200

    await TrashService(drive.session).put("alice", outer)

    assert (await drive.open(link["token"])).status_code == 404
    assert (await drive.report(link["token"], "203.0.113.9")).status_code == 404
    assert await drive.listed() == []

    await TrashService(drive.session).restore("alice", outer)
    assert (await drive.open(link["token"])).status_code == 200


async def test_reports_at_once_pause_a_link_only_at_the_third_address(drive: Drive) -> None:
    link = await drive.link()

    # Two visitors, one of them on many addresses of one IPv6 network.
    addresses = ["203.0.113.1"] * 4 + [f"2001:db8:1:1::{n}" for n in range(1, 5)]
    answers = await asyncio.gather(*(drive.report(link["token"], a) for a in addresses))
    assert {a.status_code for a in answers} == {204}
    assert await _paused(drive.session, link) is None

    late = await asyncio.gather(
        *(drive.report(link["token"], f"203.0.113.{n}") for n in range(2, 6))
    )
    # The first one pauses it, and for the others it is already a link that does not work.
    assert sorted(a.status_code for a in late) == [204, 404, 404, 404]
    assert await _paused(drive.session, link) is not None
    assert await drive.session.scalar(select(func.count()).select_from(LinkReport)) == 3


async def test_the_token_is_never_logged(drive: Drive, caplog: pytest.LogCaptureFixture) -> None:
    link = await drive.link()
    drive.app.dependency_overrides.pop(deps.current_user)
    with caplog.at_level(logging.DEBUG, logger="dbx"):
        await drive.open(link["token"])
        await drive.report(link["token"], "203.0.113.1")
        await drive.session.execute(update(ShareLink).values(expires_at=datetime.now(UTC)))
        await drive.session.commit()
        await drive.open(link["token"])
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("dbx")]
    assert not any(link["token"] in message for message in ours)
