import tomllib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from dbx.core.config import Settings
from dbx.main import create_app

HTML = {"accept": "text/html"}


@pytest.fixture
async def spa_client(tmp_path: Path) -> AsyncIterator[AsyncClient]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>dbx</title>")
    (tmp_path / "assets" / "app.js").write_text("console.log('dbx')")
    app = create_app(Settings(frontend_dir=str(tmp_path)))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


async def test_spa_is_served_at_root(spa_client: AsyncClient) -> None:
    response = await spa_client.get("/", headers=HTML)

    assert response.status_code == 200
    assert "<title>dbx</title>" in response.text


async def test_spa_client_routes_fall_back_to_index(spa_client: AsyncClient) -> None:
    response = await spa_client.get("/files/some/folder", headers=HTML)

    assert response.status_code == 200
    assert "<title>dbx</title>" in response.text


async def test_spa_static_asset_is_served(spa_client: AsyncClient) -> None:
    response = await spa_client.get("/assets/app.js")

    assert response.status_code == 200
    assert "dbx" in response.text


async def test_api_routes_take_priority_over_spa(spa_client: AsyncClient) -> None:
    response = await spa_client.get("/api/v1/healthz", headers=HTML)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("accept", ["application/json", "*/*"])
async def test_unknown_api_path_is_problem_404_for_api_clients(
    spa_client: AsyncClient, accept: str
) -> None:
    # Only browser navigations (Accept: text/html) fall back to index.html; Vercel's
    # generated routes behave the same way.
    response = await spa_client.get("/api/v1/nope", headers={"accept": accept})

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["instance"] == "/api/v1/nope"


async def test_app_starts_without_built_spa(tmp_path: Path) -> None:
    app = create_app(Settings(frontend_dir=str(tmp_path / "missing")))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        response = await ac.get("/", headers=HTML)

    assert response.status_code == 404


def test_vercel_puts_the_spa_on_the_cdn_although_the_app_has_middleware() -> None:
    """Without `cdn = true` Vercel builds no SPA files and the deploy fails (DRO-124)."""
    pyproject = Path(__file__).parents[2] / "pyproject.toml"
    static = tomllib.loads(pyproject.read_text())["tool"]["vercel"]["fastapi"]["static"]

    assert not create_app(Settings()).user_middleware or static.get("cdn") is True
