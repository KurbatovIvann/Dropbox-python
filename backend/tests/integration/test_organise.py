"""Rename and move against real Postgres, moves racing each other included (DRO-102)."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.api.problems import STATUS_OF
from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.core.errors import AppError
from dbx.repositories.users import UserRepository
from dbx.services.folders import FolderService
from dbx.services.organise import OrganiseService

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


@pytest.fixture
async def folders(session: AsyncSession) -> FolderService:
    await UserRepository(session).create("alice", "alice@example.com")
    await session.commit()
    return FolderService(session)


async def move_at_once(moves: list[tuple[uuid.UUID, uuid.UUID | None]]) -> list[int]:
    """Each move in its own session, all at the same time; 200 or the problem's status."""
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def one(node_id: uuid.UUID, parent_id: uuid.UUID | None) -> int:
        async with factory() as s:
            try:
                await OrganiseService(s).change("alice", node_id, parent_id=parent_id)
            except AppError as exc:
                return STATUS_OF[type(exc)]
            return 200

    return sorted(await asyncio.gather(*(one(*move) for move in moves)))


async def test_a_moved_folder_takes_its_contents_along(
    session: AsyncSession, folders: FolderService
) -> None:
    a = await folders.create("alice", "a", None)
    b = await folders.create("alice", "b", None)
    inner = await folders.create("alice", "inner", a.id)

    moved = await OrganiseService(session).change("alice", a.id, name="a2", parent_id=b.id)

    assert (moved.name, moved.parent_id) == ("a2", b.id)
    assert [c.name for c in (await folders.open("alice", inner.id)).breadcrumbs] == [
        "b",
        "a2",
        "inner",
    ]
    assert [f.name for f in (await folders.open("alice", None)).folders] == ["b"]


async def test_opposite_moves_at_once_never_make_a_cycle(
    session: AsyncSession, folders: FolderService
) -> None:
    for i in range(5):
        a = await folders.create("alice", f"a{i}", None)
        a_low = await folders.create("alice", "low", a.id)
        b = await folders.create("alice", f"b{i}", None)
        b_low = await folders.create("alice", "low", b.id)

        assert await move_at_once([(a.id, b_low.id), (b.id, a_low.id)]) == [200, 409]

    root = (await folders.open("alice", None)).folders
    assert len(root) == 5  # one of each pair is still reachable from the root


async def test_two_folders_of_one_name_moved_to_one_place_at_once(
    session: AsyncSession, folders: FolderService
) -> None:
    here = await folders.create("alice", "here", None)
    there = await folders.create("alice", "there", None)
    one = await folders.create("alice", "docs", here.id)
    two = await folders.create("alice", "docs", there.id)

    assert await move_at_once([(one.id, None), (two.id, None)]) == [200, 409]
