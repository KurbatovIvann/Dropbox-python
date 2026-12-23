"""Trash against real Postgres and MinIO: groups, restore, delete, races (DRO-107)."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import S3Storage
from dbx.repositories.users import UserRepository
from dbx.services.folders import FolderService
from dbx.services.search import SearchService
from dbx.services.trash import TrashService
from tests.integration.test_uploads import Bucket, bucket

__all__ = ["bucket"]  # fixture

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


class Drive:
    """Alice's account: real rows, real objects."""

    def __init__(self, session: AsyncSession, bucket: Bucket, storage: S3Storage) -> None:
        self.session, self.bucket, self.storage = session, bucket, storage
        self.folders = FolderService(session)
        self.trash = TrashService(session, storage)

    async def folder(self, name: str, parent: uuid.UUID | None = None) -> uuid.UUID:
        return (await self.folders.create("alice", name, parent)).id

    async def file(self, name: str, parent: uuid.UUID | None = None, size: int = 3) -> uuid.UUID:
        file_id = uuid.uuid4()
        node = Node(
            id=file_id,
            owner_id="alice",
            parent_id=parent,
            kind=NodeKind.FILE,
            name=name,
            size=size,
            storage_key=f"users/alice/{file_id}",
            status=NodeStatus.READY,
        )
        self.session.add(node)
        user = await UserRepository(self.session).get_for_update("alice")
        assert user is not None
        user.used_bytes += size
        await self.session.commit()
        self.bucket.put(f"users/alice/{file_id}", b"x" * size)
        return file_id

    async def used(self) -> int:
        user = await UserRepository(self.session).get_for_update("alice")
        await self.session.commit()
        assert user is not None
        return user.used_bytes

    def stored(self, file_id: uuid.UUID) -> bool:
        return self.bucket.has(f"users/alice/{file_id}")

    async def names(self) -> list[str]:
        """The visible files, by name."""
        files = await NodeRepository(self.session).list_ready_files("alice")
        return sorted(f.name for f in files)


@pytest.fixture
async def drive(session: AsyncSession, bucket: Bucket, storage_settings: Settings) -> Drive:
    for name in ("alice", "bob"):
        await UserRepository(session).get_or_create(name, f"{name}@example.com")
    await session.commit()
    return Drive(session, bucket, S3Storage.from_settings(storage_settings))


async def test_nested_trash_is_restored_group_by_group(drive: Drive) -> None:
    top = await drive.folder("top")
    mid = await drive.folder("mid", top)
    low = await drive.folder("low", mid)
    await drive.file("in top", top, 1)
    await drive.file("in low", low, 2)
    alone = await drive.file("alone", low, 4)
    await drive.file("in root", None, 8)

    await drive.trash.put("alice", alone)
    await drive.trash.put("alice", mid)
    await drive.trash.put("alice", top)

    assert await drive.names() == ["in root"]
    assert (await drive.folders.open("alice", None)).folders == []
    items = await drive.trash.list_items("alice")
    assert [(i.item.name, i.file_count, i.size, i.folder_name) for i in items] == [
        ("top", 1, 1, None),
        ("mid", 1, 2, "top"),
        ("alone", 1, 4, "low"),
    ]
    assert await drive.trash.list_items("bob") == []
    assert await drive.used() == 15

    await drive.trash.restore("alice", top)
    assert await drive.names() == ["in root", "in top"]
    assert (await drive.trash.restore("alice", mid)).parent_id == top
    assert (await drive.trash.restore("alice", alone)).parent_id == low
    (folder,) = (await drive.folders.open("alice", None)).folders
    assert (folder.file_count, folder.size) == (3, 7)


async def test_search_never_finds_or_names_anything_in_trash(drive: Drive) -> None:
    async def found() -> list[tuple[str, str | None]]:
        files = await SearchService(drive.session).files("alice", "report")
        return sorted((f.file.name, f.folder_name) for f in files)

    docs = await drive.folder("docs")
    await drive.file("report 1", docs)
    alone = await drive.file("report 2", docs)
    await drive.trash.put("alice", alone)
    assert await found() == [("report 1", "docs")]

    await drive.trash.put("alice", docs)
    assert await found() == []

    # Its folder is still in trash, so it comes back to the root: no folder to name.
    await drive.trash.restore("alice", alone)
    assert await found() == [("report 2", None)]


async def test_a_trashed_folder_frees_its_name_and_gets_a_number_back(drive: Drive) -> None:
    first = await drive.folder("docs")
    await drive.trash.put("alice", first)
    await drive.folder("docs")

    assert (await drive.trash.restore("alice", first)).name == "docs (2)"

    names = [f.name for f in (await drive.folders.open("alice", None)).folders]
    assert names == ["docs", "docs (2)"]


async def test_deleting_forever_ends_the_group_and_nothing_else(drive: Drive) -> None:
    docs = await drive.folder("docs")
    along = await drive.file("along", docs, 1)
    alone = await drive.file("alone", docs, 2)
    kept = await drive.file("kept", None, 4)
    await drive.trash.put("alice", alone)
    await drive.trash.put("alice", docs)

    assert await drive.trash.delete_forever("alice", docs) is False

    assert [drive.stored(f) for f in (along, alone, kept)] == [False, True, True]
    assert await drive.used() == 6
    assert (await drive.trash.restore("alice", alone)).parent_id is None
    assert await drive.names() == ["alone", "kept"]


async def test_a_restore_racing_a_delete_never_brings_back_a_file_without_its_object(
    drive: Drive,
) -> None:
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def run(file_id: uuid.UUID, *, restore: bool) -> int:
        async with factory() as s:
            service = TrashService(s, drive.storage)
            try:
                if restore:
                    await service.restore("alice", file_id)
                else:
                    await service.delete_forever("alice", file_id)
            except ProblemError as exc:
                return exc.status
            return 200

    for n in range(8):
        file_id = await drive.file(f"f{n}")
        await drive.trash.put("alice", file_id)

        first = n % 2 == 0
        results = await asyncio.gather(
            run(file_id, restore=first),
            run(file_id, restore=not first),
            run(file_id, restore=False),
        )

        visible = await NodeRepository(drive.session).get_owned(file_id, "alice") is not None
        await drive.session.commit()
        assert visible == drive.stored(file_id), results
        assert await drive.used() == 3 * len(await drive.names())  # given back exactly once


async def test_two_deletes_at_once_give_the_bytes_back_once(drive: Drive) -> None:
    await drive.file("kept", None, 100)
    docs = await drive.folder("docs")
    for n in range(25):
        await drive.file(f"f{n}", docs, 2)
    await drive.trash.put("alice", docs)
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def empty() -> bool:
        async with factory() as s:
            return await TrashService(s, drive.storage).delete_forever("alice", None)

    assert list(await asyncio.gather(empty(), empty())) == [False, False]

    assert await drive.used() == 100
    left = await drive.session.scalars(
        select(Node.name).where(Node.deleted_at.is_(None), Node.owner_id == "alice")
    )
    assert left.all() == ["kept"]


async def test_the_trash_columns_are_consistent(drive: Drive) -> None:
    """Every row in trash names its group, and the group's root is in the same group."""
    docs = await drive.folder("docs")
    await drive.file("a", docs)
    await drive.trash.put("alice", docs)

    bad = await drive.session.scalar(
        text(
            "SELECT count(*) FROM nodes n LEFT JOIN nodes r ON r.id = n.trash_root_id "
            "WHERE (n.trashed_at IS NULL) <> (n.trash_root_id IS NULL) "
            "OR r.trash_root_id IS DISTINCT FROM n.trash_root_id"
        )
    )
    assert bad == 0
