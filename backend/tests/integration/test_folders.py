"""Folders against real Postgres: queries, the unique index and concurrent creates (DRO-101)."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.users import UserRepository
from dbx.services.folders import FolderService
from dbx.services.nodes import MAX_NODES

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


@pytest.fixture
async def folders(session: AsyncSession) -> FolderService:
    users = UserRepository(session)
    await users.get_or_create("alice", "alice@example.com")
    await users.get_or_create("bob", "bob@example.com")
    await session.commit()
    return FolderService(session)


async def add_file(
    session: AsyncSession,
    parent_id: uuid.UUID | None,
    size: int,
    status: NodeStatus = NodeStatus.READY,
) -> uuid.UUID:
    node = Node(
        id=uuid.uuid4(),
        owner_id="alice",
        parent_id=parent_id,
        kind=NodeKind.FILE,
        name=f"{size}.txt",
        size=size,
        status=status,
    )
    session.add(node)
    await session.commit()
    return node.id


async def create_at_once(names: list[str]) -> list[int]:
    """One session per name, all at the same time; 201 or the problem's status for each."""
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def one(name: str) -> int:
        async with factory() as s:
            try:
                await FolderService(s).create("alice", name, None)
            except ProblemError as exc:
                return exc.status
            return 201

    return sorted(await asyncio.gather(*(one(name) for name in names)))


async def test_contents_path_and_totals_of_the_whole_subtree(
    session: AsyncSession, folders: FolderService
) -> None:
    top = await folders.create("alice", "top", None)
    mid = await folders.create("alice", "mid", top.id)
    low = await folders.create("alice", "low", mid.id)
    await folders.create("alice", "Empty", None)
    await folders.create("bob", "bob's", None)
    in_root = await add_file(session, None, 1)
    in_top = await add_file(session, top.id, 10)
    await add_file(session, mid.id, 100)
    await add_file(session, low.id, 1000)
    await add_file(session, low.id, 5000, NodeStatus.PENDING)
    gone = await add_file(session, low.id, 7000)
    await session.execute(update(Node).where(Node.id == gone).values(deleted_at=func.now()))
    await session.commit()

    root = await folders.open("alice", None)
    assert root.breadcrumbs == []
    assert [(f.name, f.file_count, f.size) for f in root.folders] == [
        ("Empty", 0, 0),
        ("top", 3, 1110),
    ]
    assert [f.id for f in root.files] == [in_root]

    opened = await folders.open("alice", top.id)
    assert [(f.name, f.file_count, f.size) for f in opened.folders] == [("mid", 2, 1100)]
    assert [(f.id, f.parent_id) for f in opened.files] == [(in_top, top.id)]

    deepest = await folders.open("alice", low.id)
    assert [(c.id, c.name) for c in deepest.breadcrumbs] == [
        (top.id, "top"),
        (mid.id, "mid"),
        (low.id, "low"),
    ]
    assert [f.size for f in deepest.files] == [1000]


async def test_concurrent_creates_of_one_name_make_one_folder(
    session: AsyncSession, folders: FolderService
) -> None:
    assert await create_at_once(["same"] * 5) == [201, 409, 409, 409, 409]

    assert await session.scalar(select(func.count()).select_from(Node)) == 1


async def test_concurrent_creates_cannot_pass_the_item_limit(
    session: AsyncSession, folders: FolderService
) -> None:
    await session.execute(
        insert(Node),
        [
            {"owner_id": "alice", "kind": NodeKind.FILE, "name": "f", "status": NodeStatus.READY}
            for _ in range(MAX_NODES - 1)
        ],
    )
    await session.commit()

    assert await create_at_once(["a", "b", "c"]) == [201, 409, 409]


async def test_the_index_refuses_a_second_folder_even_without_the_lock(
    session: AsyncSession, folders: FolderService
) -> None:
    top = await folders.create("alice", "docs", None)
    await folders.create("bob", "docs", None)  # another owner
    await folders.create("alice", "docs", top.id)  # another place
    top_id = top.id

    for parent_id in (None, top_id):
        session.add(
            Node(
                owner_id="alice",
                parent_id=parent_id,
                kind=NodeKind.FOLDER,
                name="docs",
                status=NodeStatus.READY,
            )
        )
        with pytest.raises(IntegrityError, match="uq_nodes_visible_folder_name"):
            await session.commit()
        await session.rollback()


async def test_the_name_of_a_deleted_folder_is_free_again(
    session: AsyncSession, folders: FolderService
) -> None:
    first = await folders.create("alice", "docs", None)
    await session.execute(update(Node).where(Node.id == first.id).values(deleted_at=func.now()))
    await session.commit()

    second = await folders.create("alice", "docs", None)

    assert [f.id for f in (await folders.open("alice", None)).folders] == [second.id]
    with pytest.raises(ProblemError) as exc:
        await folders.open("alice", first.id)
    assert exc.value.status == 404
