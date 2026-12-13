"""Readiness against real Postgres and MinIO.

CI starts both as containers and sets DBX_INTEGRATION=1 (job `test-backend`). Locally these
tests are skipped unless you start the same services and export the same variables.
"""

import os

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO running",
)


async def test_readyz_is_200_when_postgres_and_storage_are_reachable(
    client: AsyncClient,
) -> None:
    response = await client.get("/api/v1/readyz")

    assert response.status_code == 200, response.text
    assert {c["name"]: c["ok"] for c in response.json()["checks"]} == {
        "postgres": True,
        "storage": True,
    }
