"""The search query against real Postgres (DRO-105)."""

import os
import unicodedata
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.users import UserRepository

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


async def add_files(session: AsyncSession, *names: str, owner: str = "alice") -> list[Node]:
    """Files at the top level, the first one the newest."""
    await UserRepository(session).get_or_create(owner, f"{owner}@example.com")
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


async def search(session: AsyncSession, text: str, limit: int = 50) -> list[str]:
    found = await NodeRepository(session).search_ready_files("alice", text, limit)
    return [node.name for node, _ in found]


async def test_newest_first_up_to_the_limit(session: AsyncSession) -> None:
    await add_files(session, "b laptop.txt", "notes.txt", "a laptop.txt", "laptop.txt")

    assert await search(session, "laptop", limit=2) == ["b laptop.txt", "a laptop.txt"]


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


async def test_only_the_owners_visible_files(session: AsyncSession) -> None:
    _, pending, deleted = await add_files(session, "report 1", "report 2", "report 3")
    pending.status = NodeStatus.PENDING
    deleted.deleted_at = NOW
    await add_files(session, "report of bob", owner="bob")
    await session.flush()

    assert await search(session, "report") == ["report 1"]


async def test_the_folder_comes_along(session: AsyncSession) -> None:
    top, inside = await add_files(session, "receipt 1", "receipt 2")
    folder = Node(owner_id="alice", kind=NodeKind.FOLDER, name="Contracts", status=NodeStatus.READY)
    session.add(folder)
    await session.flush()
    inside.parent_id = folder.id
    await session.flush()

    found = await NodeRepository(session).search_ready_files("alice", "receipt", 50)

    assert found == [(top, None), (inside, folder)]
