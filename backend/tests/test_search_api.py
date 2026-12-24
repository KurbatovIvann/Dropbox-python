"""GET /search with in-memory repositories (DRO-105, DRO-123).

The SQL itself: integration/test_search.py.
"""

import unicodedata
import uuid

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.services.search import SearchService, get_search_service
from dbx.services.users import CurrentUser
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories


@pytest.fixture
def db(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    """Requests act as alice."""
    use_fake_repositories(monkeypatch)
    session = FakeSession()
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser("alice", "a@example.com")
    app.dependency_overrides[get_search_service] = lambda: SearchService(
        session  # type: ignore[arg-type]
    )
    return session


def add(
    db: FakeSession, name: str, kind: NodeKind = NodeKind.FILE, parent: Node | None = None
) -> Node:
    node = Node(
        id=uuid.uuid4(),
        owner_id="alice",
        parent_id=parent.id if parent else None,
        kind=kind,
        name=name,
        size=3,
        content_type="text/plain",
        status=NodeStatus.READY if kind == NodeKind.FILE else NodeStatus.PENDING,
        created_at=NOW,
    )
    db.nodes[node.id] = node
    return node


async def test_a_file_comes_with_its_path(client: AsyncClient, db: FakeSession) -> None:
    top = add(db, "Contracts", NodeKind.FOLDER)
    folder = add(db, "2026", NodeKind.FOLDER, parent=top)
    inside = add(db, "laptop-receipt.pdf", parent=folder)
    add(db, "Laptop.txt")
    add(db, "notes.txt")

    response = await client.get("/api/v1/search", params={"q": " laptop "})

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert response.json()["folders"] == []
    items = {item["name"]: item for item in response.json()["items"]}
    assert items.keys() == {"laptop-receipt.pdf", "Laptop.txt"}
    assert items["Laptop.txt"]["path"] == []
    assert items["laptop-receipt.pdf"] == {
        "id": str(inside.id),
        "name": "laptop-receipt.pdf",
        "size": 3,
        "content_type": "text/plain",
        "created_at": "2026-12-13T12:00:00Z",
        "parent_id": str(folder.id),
        "path": [
            {"id": str(top.id), "name": "Contracts"},
            {"id": str(folder.id), "name": "2026"},
        ],
    }


async def test_folders_are_found_with_what_they_hold(client: AsyncClient, db: FakeSession) -> None:
    top = add(db, "Home", NodeKind.FOLDER)
    folder = add(db, "Laptops", NodeKind.FOLDER, parent=top)
    add(db, "receipt.pdf", parent=folder)

    response = await client.get("/api/v1/search", params={"q": "laptop"})

    assert response.json() == {
        "folders": [
            {
                "id": str(folder.id),
                "name": "Laptops",
                "parent_id": str(top.id),
                "created_at": "2026-12-13T12:00:00Z",
                "file_count": 1,
                "size": 3,
                "path": [{"id": str(top.id), "name": "Home"}],
            }
        ],
        "items": [],
        "total": 1,
    }


async def test_50_matches_at_a_time(client: AsyncClient, db: FakeSession) -> None:
    for number in range(51):
        add(db, f"photo {number}.jpg")

    pages = [
        (await client.get("/api/v1/search", params={"q": "photo", "offset": offset})).json()
        for offset in (0, 50)
    ]

    assert [(len(page["items"]), page["total"]) for page in pages] == [(50, 51), (1, 51)]
    assert len({item["id"] for page in pages for item in page["items"]}) == 51


async def test_a_decomposed_query_is_composed(client: AsyncClient, db: FakeSession) -> None:
    add(db, "Мій файл.txt")

    response = await client.get(
        "/api/v1/search", params={"q": unicodedata.normalize("NFD", "мій файл")}
    )

    assert [item["name"] for item in response.json()["items"]] == ["Мій файл.txt"]


@pytest.mark.usefixtures("db")
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"q": "a"},
        {"q": " a "},
        {"q": "a" * 256},
        {"q": "a\0b"},
        {"q": "ab", "offset": "-1"},
    ],
)
async def test_a_bad_query_is_422(client: AsyncClient, params: dict[str, str]) -> None:
    response = await client.get("/api/v1/search", params=params)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
