"""/readyz with the real TCP probes pointed at addresses where nothing listens.

This is the "services down" half of DRO-7; the "services up" half is
backend/tests/integration (runs with DBX_INTEGRATION=1 after `make services-up`).
"""

from fastapi import FastAPI
from httpx import AsyncClient

from dbx.core.config import Settings, get_settings


async def test_readyz_returns_503_when_services_are_unreachable(
    app: FastAPI, client: AsyncClient
) -> None:
    # Port 1 on loopback is never served: the default probes, pointed at nothing.
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx",
        storage_endpoint_url="http://127.0.0.1:1",
        readiness_timeout_s=1,
    )

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert {c["name"]: c["ok"] for c in response.json()["checks"]} == {
        "postgres": False,
        "storage": False,
    }
