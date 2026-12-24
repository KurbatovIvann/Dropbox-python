"""QA acceptance tests for DRO-123 (ADR-010): search over all files and folders of one person."""

import os
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.users import UserRepository
from dbx.services.search import SearchService

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


async def add(
    session: AsyncSession,
    owner: str,
    name: str,
    parent: Node | None = None,
    kind: NodeKind = NodeKind.FILE,
) -> Node:
    node = Node(
        owner_id=owner,
        kind=kind,
        name=name,
        size=3,
        status=NodeStatus.READY,
        parent_id=parent.id if parent else None,
    )
    session.add(node)
    await session.flush()
    return node


@pytest.fixture
async def people(session: AsyncSession) -> None:
    for owner in ("alice", "bob"):
        await UserRepository(session).create(owner, f"{owner}@example.com")


@pytest.mark.usefixtures("people")
async def test_the_pages_hold_every_match_once(session: AsyncSession) -> None:
    expected: set[uuid.UUID] = set()
    for number in range(4):
        folder = await add(session, "alice", f"Trip {number}", kind=NodeKind.FOLDER)
        expected.add(folder.id)
        expected |= {(await add(session, "alice", f"trip {n}.jpg", folder)).id for n in range(30)}

    # Everything here was created in one transaction, so at the very same moment.
    pages = [await SearchService(session).search("alice", "trip", at) for at in (0, 50, 100)]

    found = [f.item.id for page in pages for f in page.folders]
    found += [f.item.id for page in pages for f in page.files]
    assert len(found) == len(expected) == 124
    assert set(found) == expected
    assert [len(page.folders) for page in pages] == [4, 0, 0]
    assert {page.total for page in pages} == {124}


@pytest.mark.usefixtures("people")
async def test_another_persons_folders_never_show(session: AsyncSession) -> None:
    theirs = await add(session, "bob", "Taxes", kind=NodeKind.FOLDER)
    await add(session, "bob", "taxes.pdf", theirs)
    mine = await add(session, "alice", "Taxes", kind=NodeKind.FOLDER)

    page = await SearchService(session).search("alice", "taxes")

    assert [f.item.id for f in page.folders] == [mine.id]
    assert (page.files, page.total, page.folders[0].item.file_count) == ([], 1, 0)


@pytest.mark.usefixtures("people")
async def test_a_wildcard_does_not_lift_a_worse_match(session: AsyncSession) -> None:
    exact = await add(session, "alice", "a_b.txt")
    await add(session, "alice", "axb a_b.txt")

    page = await SearchService(session).search("alice", "A_B")

    assert page.total == 2
    assert page.files[0].item.id == exact.id
