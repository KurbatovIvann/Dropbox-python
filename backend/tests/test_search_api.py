"""GET /search with in-memory repositories (DRO-105). The SQL itself: integration/test_search.py."""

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


async def test_a_match_comes_with_its_folder(client: AsyncClient, db: FakeSession) -> None:
    folder = add(db, "Contracts", NodeKind.FOLDER)
    inside = add(db, "laptop-receipt.pdf", parent=folder)
    add(db, "Laptop.txt")
    add(db, "notes.txt")

    response = await client.get("/api/v1/search", params={"q": " laptop "})

    assert response.status_code == 200
    items = {item["name"]: item for item in response.json()["items"]}
    assert items.keys() == {"laptop-receipt.pdf", "Laptop.txt"}
    assert items["Laptop.txt"]["folder"] is None
    assert items["laptop-receipt.pdf"] == {
        "id": str(inside.id),
        "name": "laptop-receipt.pdf",
        "size": 3,
        "content_type": "text/plain",
        "created_at": "2026-12-13T12:00:00Z",
        "parent_id": str(folder.id),
        "folder": {"id": str(folder.id), "name": "Contracts"},
    }


async def test_at_most_50_matches(client: AsyncClient, db: FakeSession) -> None:
    for number in range(51):
        add(db, f"photo {number}.jpg")

    response = await client.get("/api/v1/search", params={"q": "photo"})

    assert len(response.json()["items"]) == 50


async def test_a_decomposed_query_is_composed(client: AsyncClient, db: FakeSession) -> None:
    add(db, "Мій файл.txt")

    response = await client.get(
        "/api/v1/search", params={"q": unicodedata.normalize("NFD", "мій файл")}
    )

    assert [item["name"] for item in response.json()["items"]] == ["Мій файл.txt"]


@pytest.mark.usefixtures("db")
@pytest.mark.parametrize("params", [{}, {"q": "a"}, {"q": " a "}, {"q": "a" * 256}, {"q": "a\0b"}])
async def test_a_bad_query_is_422(client: AsyncClient, params: dict[str, str]) -> None:
    response = await client.get("/api/v1/search", params=params)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
