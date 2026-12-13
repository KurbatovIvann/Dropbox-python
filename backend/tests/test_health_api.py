from collections.abc import Callable

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.core.config import Settings, get_settings
from dbx.repositories.probes import DependencyProbe
from tests.conftest import FakeProbe

UseProbes = Callable[[list[DependencyProbe]], None]


@pytest.mark.parametrize("path", ["/api/v1/healthz", "/healthz"])
async def test_healthz_returns_200_without_dependencies(
    client: AsyncClient, use_probes: UseProbes, path: str
) -> None:
    # Probes that would fail prove liveness never touches them.
    use_probes([FakeProbe("postgres", ok=False, reason="down")])

    response = await client.get(path)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_returns_200_when_all_dependencies_are_up(
    client: AsyncClient, use_probes: UseProbes
) -> None:
    use_probes([FakeProbe("postgres", ok=True), FakeProbe("storage", ok=True)])

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert [c["name"] for c in body["checks"]] == ["postgres", "storage"]


@pytest.mark.parametrize("down", ["postgres", "storage"])
async def test_readyz_returns_problem_json_503_when_a_dependency_is_down(
    client: AsyncClient, use_probes: UseProbes, down: str
) -> None:
    use_probes(
        [
            FakeProbe("postgres", ok=down != "postgres", reason="timeout"),
            FakeProbe("storage", ok=down != "storage", reason="timeout"),
        ]
    )

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 503
    assert body["title"] == "Service not ready"
    assert body["instance"] == "/api/v1/readyz"
    failed = [c["name"] for c in body["checks"] if not c["ok"]]
    assert failed == [down]


async def test_readyz_is_503_with_default_probes_when_nothing_is_configured(
    app: FastAPI, client: AsyncClient
) -> None:
    # Ignore DBX_* variables and .env from the environment (CI sets them for integration tests).
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url="", storage_endpoint_url=""
    )

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 503
    reasons = {c["name"]: c["reason"] for c in response.json()["checks"]}
    assert reasons == {"postgres": "not configured", "storage": "not configured"}


async def test_unknown_route_returns_problem_json(client: AsyncClient) -> None:
    response = await client.get("/api/v1/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Not Found"


async def test_openapi_is_served_under_api_v1(client: AsyncClient) -> None:
    response = await client.get("/api/v1/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/healthz" in paths
    assert "/api/v1/readyz" in paths


async def test_validation_errors_return_problem_json(app: FastAPI, client: AsyncClient) -> None:
    @app.get("/api/v1/_echo")
    async def _echo(n: int) -> int:  # pragma: no cover - never reached
        return n

    response = await client.get("/api/v1/_echo", params={"n": "nope"})

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == 422
    assert body["errors"][0]["loc"] == ["query", "n"]


async def test_malformed_database_url_keeps_healthz_up_and_readyz_explains(
    app: FastAPI, client: AsyncClient
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url="not a url", storage_endpoint_url=""
    )

    assert (await client.get("/healthz")).status_code == 200
    ready = await client.get("/api/v1/readyz")

    assert ready.status_code == 503
    checks = {c["name"]: c["reason"] for c in ready.json()["checks"]}
    assert checks["postgres"] == "invalid url"
