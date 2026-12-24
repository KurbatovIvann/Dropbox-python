"""The search query against real Postgres (DRO-105, DRO-123)."""

import os
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.users import UserRepository
from dbx.services.folders import Crumb
from dbx.services.search import SearchService

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


async def add_files(session: AsyncSession, *names: str, owner: str = "alice") -> list[Node]:
    """Files at the top level, the first one the newest."""
    await UserRepository(session).create(owner, f"{owner}@example.com")
    nodes = [
        Node(
            owner_id=owner,
            kind=NodeKind.FILE,
            name=name,
            size=3,
            status=NodeStatus.READY,
            created_at=NOW - timedelta(minutes=age),
        )
        for age, name in enumerate(names)
    ]
    session.add_all(nodes)
    await session.flush()
    return nodes


async def search(session: AsyncSession, text: str, offset: int = 0, limit: int = 50) -> list[str]:
    found, _ = await NodeRepository(session).search("alice", text.split(), offset, limit)
    return [node.name for node in found]


async def add_folder(session: AsyncSession, name: str, parent: Node | None = None) -> Node:
    folder = Node(
        owner_id="alice",
        kind=NodeKind.FOLDER,
        name=name,
        status=NodeStatus.READY,
        parent_id=parent.id if parent else None,
    )
    session.add(folder)
    await session.flush()
    return folder


async def test_better_matches_first_then_newer_ones(session: AsyncSession) -> None:
    await add_files(
        session,
        "mylaptop.txt",
        "old-laptop.txt",
        "notes.txt",
        "my laptop.txt",
        "laptop bag.txt",
        "Laptop.pdf",
    )
    await add_folder(session, "mylaptops")

    assert await search(session, "laptop") == [
        "mylaptops",
        "Laptop.pdf",
        "laptop bag.txt",
        "old-laptop.txt",
        "my laptop.txt",
        "mylaptop.txt",
    ]


async def test_pages_with_the_number_of_all_matches(session: AsyncSession) -> None:
    await add_files(session, "photo 1", "photo 2", "photo 3", "notes")

    assert await search(session, "photo", limit=2) == ["photo 1", "photo 2"]
    assert await search(session, "photo", offset=2, limit=2) == ["photo 3"]
    _, total = await NodeRepository(session).search("alice", ["photo"], 0, 2)
    assert total == 3
    assert await NodeRepository(session).search("alice", ["photo"], 9, 2) == ([], 0)


async def test_every_word_in_any_order(session: AsyncSession) -> None:
    await add_files(session, "Звіт за травень 2026.pdf", "Звіт 2025.pdf", "2026.txt")

    assert await search(session, "2026 звіт") == ["Звіт за травень 2026.pdf"]


async def test_a_new_name_is_found_at_once(session: AsyncSession) -> None:
    (node,) = await add_files(session, "draft.txt")
    node.name = "ДОГОВІР.txt"
    await session.flush()

    assert await search(session, "draft") == []
    assert await search(session, "договір") == ["ДОГОВІР.txt"]


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("LAPTOP", "Old laptop.zip"),
        ("ДОГОВІР", "договір оренди.pdf"),
        ("їжак", "ЇЖАК.png"),
        ("мій", unicodedata.normalize("NFD", "Мій файл.txt")),
    ],
)
async def test_case_and_composition_do_not_matter(
    session: AsyncSession, text: str, name: str
) -> None:
    await add_files(session, name, "other.txt")

    assert await search(session, text) == [name]


@pytest.mark.parametrize(
    ("text", "name"), [("0%", "100% done.txt"), ("a_b", "a_b.txt"), ("a\\b", "a\\b.txt")]
)
async def test_pattern_characters_are_plain(session: AsyncSession, text: str, name: str) -> None:
    await add_files(session, name, "100 done.txt", "axb.txt", "ab.txt")

    assert await search(session, text) == [name]


async def test_only_what_the_owner_can_see(session: AsyncSession) -> None:
    _, pending, deleted, trashed = await add_files(
        session, "report 1", "report 2", "report 3", "report 4"
    )
    pending.status = NodeStatus.PENDING
    deleted.deleted_at = NOW
    trashed.trashed_at = NOW
    (await add_folder(session, "reports")).trashed_at = NOW
    await add_files(session, "report of bob", owner="bob")
    await session.flush()

    assert await search(session, "report") == ["report 1"]


async def test_the_service_adds_paths_and_folder_totals(session: AsyncSession) -> None:
    top_file, inside = await add_files(session, "receipt 1", "receipt 2")
    top = await add_folder(session, "Contracts")
    receipts = await add_folder(session, "Receipts", top)
    inside.parent_id = receipts.id
    await session.flush()

    page = await SearchService(session).search("alice", "receipt")

    crumbs = [Crumb(top.id, "Contracts"), Crumb(receipts.id, "Receipts")]
    assert page.total == 3
    assert [(f.item.id, f.path) for f in page.files] == [(top_file.id, []), (inside.id, crumbs)]
    (folder,) = page.folders
    assert (folder.item.id, folder.item.file_count, folder.item.size) == (receipts.id, 1, 3)
    assert folder.path == crumbs[:1]


async def test_a_search_reads_the_index_alone(session: AsyncSession) -> None:
    """The point of `search_name` and `ix_nodes_search`: no row is read to be left out."""
    await add_files(session, *(f"file {number}" for number in range(500)))
    await session.commit()
    async with get_engine(Settings()).connect() as connection:
        # Postgres skips the rows only where VACUUM, or its automatic one, has been.
        await (await connection.execution_options(isolation_level="AUTOCOMMIT")).execute(
            text("VACUUM ANALYZE nodes")
        )
    # A table this small is as cheap to read whole.
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    await session.execute(text("SET LOCAL enable_bitmapscan = off"))

    plan = await session.scalars(
        text(
            "EXPLAIN SELECT id, kind, created_at FROM nodes WHERE owner_id = 'alice'"
            " AND deleted_at IS NULL AND trashed_at IS NULL"
            " AND (kind = 'folder' OR status = 'ready') AND search_name LIKE '%le 4%'"
        )
    )

    assert "Index Only Scan using ix_nodes_search" in "\n".join(plan)
