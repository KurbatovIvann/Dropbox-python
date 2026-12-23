"""HTTP contract of PATCH /nodes/{id} with fake repositories (DRO-102)."""

import uuid

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services.organise import OrganiseService, get_organise_service
from dbx.services.users import CurrentUser
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


@pytest.fixture(autouse=True)
def _signed_in(app: FastAPI, db: FakeSession, monkeypatch: pytest.MonkeyPatch) -> None:
    use_fake_repositories(monkeypatch)
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser("alice", "alice@example.com")
    app.dependency_overrides[get_organise_service] = lambda: OrganiseService(db)  # type: ignore[arg-type]


def add(
    db: FakeSession,
    name: str,
    parent: Node | None = None,
    kind: NodeKind = NodeKind.FOLDER,
) -> Node:
    node = Node(
        id=uuid.uuid4(),
        owner_id="alice",
        parent_id=parent.id if parent else None,
        kind=kind,
        name=name,
        size=0,
        status=NodeStatus.READY,
        created_at=NOW,
    )
    db.nodes[node.id] = node
    return node


async def patch(client: AsyncClient, node: Node, **body: object) -> tuple[int, dict[str, object]]:
    payload = {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in body.items()}
    response = await client.patch(f"/api/v1/nodes/{node.id}", json=payload)
    if response.status_code >= 400:
        assert response.headers["content-type"] == "application/problem+json"
    return response.status_code, response.json()


async def test_a_rename_keeps_the_place_and_a_move_keeps_the_name(
    client: AsyncClient, db: FakeSession
) -> None:
    docs, work = add(db, "docs"), add(db, "work")
    file = add(db, "a.txt", docs, NodeKind.FILE)

    assert await patch(client, file, name="b.txt") == (
        200,
        {"id": str(file.id), "kind": "file", "name": "b.txt", "parent_id": str(docs.id)},
    )
    status, body = await patch(client, file, parent_id=work.id)
    assert (status, body["name"], body["parent_id"]) == (200, "b.txt", str(work.id))
    assert (file.name, file.parent_id) == ("b.txt", work.id)
    assert db.locks[0] == "user:alice"


async def test_both_change_in_one_step_and_null_means_the_root(
    client: AsyncClient, db: FakeSession
) -> None:
    folder = add(db, "old", add(db, "docs"))

    status, body = await patch(client, folder, name="new", parent_id=None)

    assert status == 200
    assert body == {"id": str(folder.id), "kind": "folder", "name": "new", "parent_id": None}
    assert db.commits == 1


async def test_a_folder_cannot_go_into_itself_or_below(
    client: AsyncClient, db: FakeSession
) -> None:
    top = add(db, "top")
    mid = add(db, "mid", top)
    low = add(db, "low", mid)

    for destination in (top, mid, low):
        status, _ = await patch(client, top, name="renamed", parent_id=destination.id)
        assert status == 409
    assert (top.name, top.parent_id, db.commits) == ("top", None, 0)
    assert (await patch(client, low, parent_id=top.id))[0] == 200


async def test_a_taken_folder_name_is_409_for_rename_and_move(
    client: AsyncClient, db: FakeSession
) -> None:
    docs = add(db, "docs")
    inner = add(db, "docs", docs)
    other = add(db, "other")

    for node, change in ((other, {"name": "docs"}), (inner, {"parent_id": None})):
        status, body = await patch(client, node, **change)
        assert (status, body["detail"]) == (409, "A folder with this name already exists here.")
    assert (await patch(client, docs, name="docs", parent_id=None))[0] == 200  # its own name
    assert (await patch(client, inner, name="docs 2", parent_id=None))[0] == 200


async def test_files_may_share_a_name(client: AsyncClient, db: FakeSession) -> None:
    add(db, "a.txt", kind=NodeKind.FILE)
    add(db, "docs")
    file = add(db, "b.txt", kind=NodeKind.FILE)

    assert (await patch(client, file, name="a.txt"))[0] == 200
    assert (await patch(client, file, name="docs"))[0] == 200


async def test_what_is_not_the_callers_is_404(client: AsyncClient, db: FakeSession) -> None:
    mine = add(db, "a.txt", kind=NodeKind.FILE)
    another = add(db, "c.txt", kind=NodeKind.FILE)
    pending = add(db, "p.txt", kind=NodeKind.FILE)
    pending.status = NodeStatus.PENDING
    theirs = add(db, "theirs")
    theirs.owner_id = "bob"

    assert (await patch(client, theirs, name="x"))[0] == 404
    assert (await patch(client, pending, name="x"))[0] == 404
    for destination in (theirs.id, another.id, uuid.uuid4()):
        assert (await patch(client, mine, name="x", parent_id=destination))[0] == 404
    assert (theirs.name, mine.name, mine.parent_id, db.commits) == ("theirs", "a.txt", None, 0)


@pytest.mark.parametrize(
    "body", [{}, {"name": None}, {"name": ""}, {"name": "a/b"}, {"parent_id": "root"}]
)
async def test_a_bad_change_is_422(
    client: AsyncClient, db: FakeSession, body: dict[str, object]
) -> None:
    file = add(db, "a.txt", kind=NodeKind.FILE)

    assert (await patch(client, file, **body))[0] == 422
    assert file.name == "a.txt"
