"""Readiness against real Postgres and MinIO.

CI starts both as containers and sets DBX_INTEGRATION=1 (job `test-backend`). Locally these
tests are skipped unless you start the same services and export the same variables.
"""

import os

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.core.config import Settings, get_settings

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO running",
)


async def test_readyz_is_200_when_postgres_and_storage_are_reachable(
    app: FastAPI, client: AsyncClient, storage_settings: Settings
) -> None:
    # The storage check is a HEAD on the bucket (DRO-26): it needs the bucket and keys too.
    app.dependency_overrides[get_settings] = lambda: storage_settings

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 200, response.text
    assert {c["name"]: c["ok"] for c in response.json()["checks"]} == {
        "postgres": True,
        "storage": True,
    }


async def test_readyz_storage_fails_for_a_missing_bucket(
    app: FastAPI, client: AsyncClient, storage_settings: Settings
) -> None:
    missing = storage_settings.model_copy(update={"storage_bucket": "dbx-no-such-bucket"})
    app.dependency_overrides[get_settings] = lambda: missing

    response = await client.get("/api/v1/readyz")

    assert response.status_code == 503
    checks = {c["name"]: c for c in response.json()["checks"]}
    assert checks["storage"] == {"name": "storage", "ok": False, "reason": "HTTP 404"}
    assert "dbx-no-such-bucket" not in response.text
