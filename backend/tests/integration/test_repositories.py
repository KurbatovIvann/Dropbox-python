"""Repository round-trips against real Postgres (DRO-22)."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.repositories.models import DEFAULT_QUOTA_BYTES, Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.users import UserRepository

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


def file_node(owner_id: str, name: str, status: NodeStatus = NodeStatus.READY) -> Node:
    return Node(
        owner_id=owner_id,
        kind=NodeKind.FILE,
        name=name,
        size=3,
        content_type="text/plain",
        status=status,
    )


async def test_user_is_created_once_with_default_quota(session: AsyncSession) -> None:
    users = UserRepository(session)

    created = [await users.create("sub-1", "a@example.com") for _ in range(2)]
    await session.commit()

    assert created == [True, False]
    first = await users.get("sub-1")
    assert first is not None
    assert (first.quota_bytes, first.used_bytes, first.reserved_bytes) == (
        DEFAULT_QUOTA_BYTES,
        0,
        0,
    )


async def test_concurrent_first_requests_create_one_user(session: AsyncSession) -> None:
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def first_request() -> bool:
        async with factory() as s:
            created = await UserRepository(s).create("sub-race", "r@example.com")
            await s.commit()
            return created

    created = await asyncio.gather(*(first_request() for _ in range(5)))

    assert sorted(created) == [False] * 4 + [True]
    assert await UserRepository(session).get("sub-race") is not None


async def test_node_round_trip_and_owner_isolation(session: AsyncSession) -> None:
    users, nodes = UserRepository(session), NodeRepository(session)
    await users.create("alice", "alice@example.com")
    await users.create("bob", "bob@example.com")
    older = await nodes.add(file_node("alice", "a.txt"))
    older.created_at = datetime.now(UTC) - timedelta(minutes=1)
    newer = await nodes.add(file_node("alice", "b.txt"))
    await nodes.add(file_node("alice", "pending.txt", NodeStatus.PENDING))
    bobs = await nodes.add(file_node("bob", "bob.txt"))
    await session.commit()

    listed = await nodes.list_ready_files("alice")

    assert [n.name for n in listed] == ["b.txt", "a.txt"]
    assert newer.created_at is not None
    assert await nodes.get_owned(bobs.id, "alice") is None
    owned = await nodes.get_owned(bobs.id, "bob")
    assert owned is not None
    assert (owned.name, owned.size, owned.kind) == ("bob.txt", 3, NodeKind.FILE)
