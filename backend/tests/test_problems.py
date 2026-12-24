"""Every error answer is RFC 9457 problem+json, also the ones no code of ours raised."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dbx.api.problems import STATUS_OF
from dbx.core import auth
from dbx.core.config import Settings, get_settings
from dbx.core.errors import AppError
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth


async def test_an_unexpected_error_is_a_500_that_tells_nothing_and_is_still_raised(
    app: FastAPI,
) -> None:
    @app.get("/api/v1/_boom")
    async def _boom() -> None:
        raise RuntimeError("secret-host refused")

    quiet = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=quiet, base_url="http://test") as client:
        response = await client.get("/api/v1/_boom")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": "about:blank",
        "title": "Internal Server Error",
        "status": 500,
        "detail": "Something went wrong on our side.",
        "instance": "/api/v1/_boom",
    }
    # The server sees the exception too, and logs its traceback.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="secret-host"):
            await client.get("/api/v1/_boom")


async def test_a_wrong_method_says_which_ones_are_allowed(client: AsyncClient) -> None:
    response = await client.post("/api/v1/me")

    assert response.status_code == 405
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["allow"] == "GET"


async def test_unreachable_signing_keys_are_a_503_not_an_expired_session(
    app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    neon = FakeNeonAuth()
    neon.fail = True
    monkeypatch.setitem(auth._verifiers, (JWKS_URL, ISSUER, AUDIENCE), neon.verifier())
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx",
        auth_jwks_url=JWKS_URL,
        auth_issuer=ISSUER,
        auth_audience=AUDIENCE,
    )

    response = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {neon.token()}"})

    assert response.status_code == 503
    assert response.json()["detail"] == "Sign-in is unavailable. Try again shortly."


def test_every_application_error_has_a_status() -> None:
    assert set(STATUS_OF) == set(AppError.__subclasses__())
