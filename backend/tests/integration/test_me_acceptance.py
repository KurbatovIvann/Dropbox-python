"""QA acceptance tests for DRO-23 against real Postgres (written from the spec, not the code).

Covers the users-row criteria: `{id, email}` with `id = sub`, one row under concurrent first
calls, no row for a 403 or a 401, and a case-insensitive comma-separated allowlist.
"""

import asyncio
import os
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.repositories.models import User
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

# What /me says besides who it is (ADR-011).
NEW_ACCOUNT = {
    "email_verified": True,
    "quota_bytes": 250 * 1024**2,
    "used_bytes": 0,
    "reserved_bytes": 0,
}

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

ALLOWLIST = " carol@example.com , Alice@Example.COM "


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
            "allowed_emails": ALLOWLIST,
        }
    )
    return fake


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def count_users(session: AsyncSession, user_id: str | None = None) -> int:
    query = select(func.count()).select_from(User)
    if user_id is not None:
        query = query.where(User.id == user_id)
    session.expire_all()
    return int((await session.scalar(query)) or 0)


async def test_valid_token_returns_id_and_email_and_creates_the_row(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    response = await client.get("/api/v1/me", headers=bearer(neon.token(sub="sub-alice")))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"id": "sub-alice", "email": "alice@example.com", **NEW_ACCOUNT}
    assert await count_users(session, "sub-alice") == 1


async def test_repeated_calls_are_idempotent(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = bearer(neon.token(sub="sub-repeat"))

    first = await client.get("/api/v1/me", headers=headers)
    second = await client.get("/api/v1/me", headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert await count_users(session) == 1


async def test_concurrent_first_calls_from_separate_clients_create_one_row(
    app: FastAPI, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = bearer(neon.token(sub="sub-race"))

    async def call() -> tuple[int, object]:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            r = await c.get("/api/v1/me", headers=headers)
            return r.status_code, r.json()

    results = await asyncio.gather(*(call() for _ in range(20)))

    assert {status for status, _ in results} == {200}
    assert all(
        body == {"id": "sub-race", "email": "alice@example.com", **NEW_ACCOUNT}
        for _, body in results
    )
    assert await count_users(session) == 1


async def test_allowlist_is_case_insensitive_and_comma_separated(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    alice = await client.get(
        "/api/v1/me", headers=bearer(neon.token(sub="sub-a", email="ALICE@example.com"))
    )
    carol = await client.get(
        "/api/v1/me", headers=bearer(neon.token(sub="sub-c", email="Carol@Example.Com"))
    )

    assert alice.status_code == 200
    assert alice.json()["id"] == "sub-a"
    assert alice.json()["email"].lower() == "alice@example.com"
    assert carol.status_code == 200
    assert carol.json()["id"] == "sub-c"
    assert await count_users(session) == 2


async def test_not_invited_email_is_403_problem_and_no_row(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    headers = bearer(neon.token(sub="sub-mallory", email="mallory@example.com"))

    responses = await asyncio.gather(*(client.get("/api/v1/me", headers=headers) for _ in range(3)))

    for response in responses:
        assert response.status_code == 403
        assert response.headers["content-type"] == "application/problem+json"
        assert response.json()["status"] == 403
    assert await count_users(session) == 0


async def test_invalid_token_creates_no_row(
    client: AsyncClient, neon: FakeNeonAuth, session: AsyncSession
) -> None:
    impostor = FakeNeonAuth(kid=neon.kid)

    response = await client.get("/api/v1/me", headers=bearer(impostor.token(sub="sub-forged")))

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert await count_users(session) == 0
