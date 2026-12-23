"""GET /api/v1/me against real Postgres: the users row is created once (DRO-23)."""

import asyncio
import os
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.repositories.users import UserRepository
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)


@pytest.fixture
def neon(app: FastAPI, monkeypatch: pytest.MonkeyPatch, session: AsyncSession) -> FakeNeonAuth:
    fake = FakeNeonAuth()
    verifier = fake.verifier()
    get: Callable[[str, str, str], TokenVerifier] = lambda *_: verifier  # noqa: E731
    monkeypatch.setattr(deps, "get_verifier", get)
    base = Settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={
            "auth_jwks_url": JWKS_URL,
            "auth_issuer": ISSUER,
            "auth_audience": AUDIENCE,
            "allowed_emails": "alice@example.com",
        }
    )
    return fake


async def test_first_calls_create_one_user_row(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = {"Authorization": f"Bearer {neon.token(sub='sub-me')}"}

    responses = await asyncio.gather(*(client.get("/api/v1/me", headers=headers) for _ in range(5)))

    assert [r.status_code for r in responses] == [200] * 5
    assert responses[0].json() == {
        "id": "sub-me",
        "email": "alice@example.com",
        "email_verified": True,
        "quota_bytes": 250 * 1024**2,
        "used_bytes": 0,
        "reserved_bytes": 0,
    }
    user = await UserRepository(session).get("sub-me")
    assert user is not None
    assert user.email == "alice@example.com"


async def test_not_invited_user_gets_no_row(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = {"Authorization": f"Bearer {neon.token(sub='sub-x', email='x@example.com')}"}

    response = await client.get("/api/v1/me", headers=headers)

    assert response.status_code == 403
    assert await UserRepository(session).get("sub-x") is None
