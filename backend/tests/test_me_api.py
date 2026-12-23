"""GET /api/v1/me: 401/403/503 paths without a database, and the route-table guard (DRO-23)."""

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

UNREACHABLE_DB = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"
# Routes that work without a user: health, and what a visitor with a public link needs.
PUBLIC_PATHS = {
    "/api/v1/healthz",
    "/api/v1/readyz",
    "/api/v1/public/links/{token}",
    "/api/v1/public/links/{token}/download",
    "/api/v1/public/links/{token}/report",
}


@pytest.fixture
def neon(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> FakeNeonAuth:
    fake = FakeNeonAuth()
    verifier = fake.verifier()
    get: Callable[[str, str, str], TokenVerifier] = lambda *_: verifier  # noqa: E731
    monkeypatch.setattr(deps, "get_verifier", get)
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url=UNREACHABLE_DB,
        auth_jwks_url=JWKS_URL,
        auth_issuer=ISSUER,
        auth_audience=AUDIENCE,
        allowed_emails="Alice@Example.com, bob@example.com",
    )
    return fake


@pytest.mark.usefixtures("neon")
@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic YTpi"}, {"Authorization": "Bearer not-a-jwt"}],
    ids=["none", "basic", "garbage"],
)
async def test_me_without_a_valid_token_is_401(
    client: AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get("/api/v1/me", headers=headers)

    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["www-authenticate"].startswith("Bearer")


async def test_me_with_expired_token_is_401(client: AsyncClient, neon: FakeNeonAuth) -> None:
    token = neon.token(exp=1)

    response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


async def test_me_for_an_email_not_on_the_allowlist_is_403(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    # 403 is decided before the database is touched (the DB here is unreachable).
    token = neon.token(email="mallory@example.com")

    response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    assert response.json()["detail"] == "This account is not invited."


async def test_me_with_unverified_email_is_403(client: AsyncClient, neon: FakeNeonAuth) -> None:
    token = neon.token(emailVerified=False)

    response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403


async def test_me_without_auth_configuration_is_503(app: FastAPI, client: AsyncClient) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=UNREACHABLE_DB
    )

    response = await client.get("/api/v1/me", headers={"Authorization": "Bearer x.y.z"})

    assert response.status_code == 503


async def test_me_without_a_database_is_503(app: FastAPI, client: AsyncClient) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, database_url="")

    response = await client.get("/api/v1/me")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"


def test_every_api_route_except_the_public_ones_requires_a_signed_in_user(app: FastAPI) -> None:
    # The OpenAPI schema is the public view of the route table: FastAPI 0.168 nests included
    # routers, so app.routes no longer lists their APIRoutes. `current_user` uses HTTPBearer,
    # which marks each guarded operation with that security scheme.
    paths = app.openapi()["paths"]
    unguarded = {
        f"{method.upper()} {path}"
        for path, operations in paths.items()
        if path not in PUBLIC_PATHS
        for method, operation in operations.items()
        if {"HTTPBearer": []} not in operation.get("security", [])
    }

    assert "/api/v1/me" in paths
    assert unguarded == set()
