"""QA acceptance tests for DRO-23 (written from the spec, not the code).

HTTP-level checks that need no database: the 401 matrix,
JWKS caching through the API and the route-table guard. The users-row criteria are in
`integration/test_me_acceptance.py`.
"""

import asyncio
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.api.problems import ProblemError
from dbx.core import auth
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.services.users import UserService
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

UNREACHABLE_DB = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"
PUBLIC_PATHS = {
    "/api/v1/healthz",
    "/api/v1/readyz",
    "/api/v1/public/links/{token}",
    "/api/v1/public/links/{token}/download",
    "/api/v1/public/links/{token}/preview",
    "/api/v1/public/links/{token}/report",
}
# What a request answers once its token is verified (see `verified_only`).
VERIFIED = 418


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
    )
    return fake


@pytest.fixture
def verified_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop right after the token check, before the database (it is unreachable here)."""

    async def stop(*_: object) -> None:
        raise ProblemError(VERIFIED, detail="token verified")

    monkeypatch.setattr(UserService, "current_user", stop)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def assert_problem(response: Any, status: int) -> None:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["status"] == status
    assert body["title"]


# --- Criterion 2: no / expired / wrong signature / iss / aud / alg -> 401 problem+json ---------


def _no_token(neon: FakeNeonAuth) -> dict[str, str]:
    return {}


def _expired(neon: FakeNeonAuth) -> dict[str, str]:
    now = int(time.time())
    return bearer(neon.token(iat=now - 3600, exp=now - 600))


def _wrong_signature(neon: FakeNeonAuth) -> dict[str, str]:
    return bearer(FakeNeonAuth(kid=neon.kid).token())


def _tampered_payload(neon: FakeNeonAuth) -> dict[str, str]:
    header, _, signature = neon.token().split(".")
    forged = jwt.utils.base64url_encode(b'{"sub":"admin","email":"alice@example.com"}').decode()
    return bearer(f"{header}.{forged}.{signature}")


def _wrong_iss(neon: FakeNeonAuth) -> dict[str, str]:
    return bearer(neon.token(iss="https://evil.example"))


def _wrong_aud(neon: FakeNeonAuth) -> dict[str, str]:
    return bearer(neon.token(aud="https://evil.example"))


def _alg_none(neon: FakeNeonAuth) -> dict[str, str]:
    now = int(time.time())
    claims = {
        "sub": "user-1",
        "email": "alice@example.com",
        "emailVerified": True,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 900,
    }
    return bearer(jwt.encode(claims, key="", algorithm="none", headers={"kid": neon.kid}))


def _hs256_with_public_key(neon: FakeNeonAuth) -> dict[str, str]:
    now = int(time.time())
    claims = {
        "sub": "user-1",
        "email": "alice@example.com",
        "emailVerified": True,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 900,
    }
    secret = str(neon.jwks()["keys"][0]["x"]).encode()
    return bearer(jwt.encode(claims, secret, algorithm="HS256", headers={"kid": neon.kid}))


def _unknown_kid(neon: FakeNeonAuth) -> dict[str, str]:
    return bearer(FakeNeonAuth(kid="someone-else").token())


def _bearer_without_credentials(neon: FakeNeonAuth) -> dict[str, str]:
    return {"Authorization": "bearer"}


BAD_TOKENS: dict[str, Callable[[FakeNeonAuth], dict[str, str]]] = {
    "no-token": _no_token,
    "expired": _expired,
    "wrong-signature": _wrong_signature,
    "tampered-payload": _tampered_payload,
    "wrong-iss": _wrong_iss,
    "wrong-aud": _wrong_aud,
    "alg-none": _alg_none,
    "hs256-key-confusion": _hs256_with_public_key,
    "unknown-kid": _unknown_kid,
    "bearer-without-credentials": _bearer_without_credentials,
}


@pytest.mark.parametrize("case", list(BAD_TOKENS), ids=list(BAD_TOKENS))
async def test_bad_or_missing_token_is_401_problem_with_bearer_challenge(
    client: AsyncClient, neon: FakeNeonAuth, case: str
) -> None:
    response = await client.get("/api/v1/me", headers=BAD_TOKENS[case](neon))

    assert_problem(response, 401)
    assert response.headers["www-authenticate"].split()[0] == "Bearer"


# --- Criterion 4: JWKS fetched once; unknown kid -> one rate-limited refresh ------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    # Only the auth module's clock: asyncio keeps the real one.
    monkeypatch.setattr("dbx.core.auth.time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


@pytest.mark.usefixtures("verified_only")
async def test_jwks_is_fetched_once_across_many_api_requests(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    headers = bearer(neon.token())

    for _ in range(10):
        assert (await client.get("/api/v1/me", headers=headers)).status_code == VERIFIED

    assert neon.fetches == 1


@pytest.mark.usefixtures("verified_only")
async def test_concurrent_first_requests_fetch_the_jwks_once(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    headers = bearer(neon.token())

    responses = await asyncio.gather(
        *(client.get("/api/v1/me", headers=headers) for _ in range(20))
    )

    assert [r.status_code for r in responses] == [VERIFIED] * 20
    assert neon.fetches == 1


@pytest.mark.usefixtures("verified_only")
async def test_unknown_kid_triggers_one_rate_limited_refresh(
    client: AsyncClient, neon: FakeNeonAuth, clock: Clock
) -> None:
    good = bearer(neon.token())
    forged = bearer(neon.token(kid="forged"))
    assert (await client.get("/api/v1/me", headers=good)).status_code == VERIFIED
    assert neon.fetches == 1

    # Within the refresh interval: a flood of unknown kids fetches nothing.
    clock.now += 10
    for _ in range(10):
        assert (await client.get("/api/v1/me", headers=forged)).status_code == 401
    assert neon.fetches == 1

    # After the interval: concurrent unknown kids cause exactly one refresh.
    clock.now += auth.JWKS_MIN_REFRESH_S
    responses = await asyncio.gather(*(client.get("/api/v1/me", headers=forged) for _ in range(10)))
    assert [r.status_code for r in responses] == [401] * 10
    assert neon.fetches == 2

    # Known kids do not refresh while the keys are fresh.
    clock.now += 1
    for _ in range(5):
        assert (await client.get("/api/v1/me", headers=good)).status_code == VERIFIED
    assert neon.fetches == 2


@pytest.mark.usefixtures("verified_only")
async def test_rotated_key_is_accepted_after_one_refresh(
    client: AsyncClient, neon: FakeNeonAuth, clock: Clock
) -> None:
    assert (await client.get("/api/v1/me", headers=bearer(neon.token()))).status_code == VERIFIED
    neon.kid = "rotated"
    clock.now += auth.JWKS_MIN_REFRESH_S + 1

    response = await client.get("/api/v1/me", headers=bearer(neon.token()))

    assert response.status_code == VERIFIED  # with the new key
    assert neon.fetches == 2


@pytest.mark.usefixtures("verified_only")
async def test_withdrawn_key_is_401_after_an_hour(
    client: AsyncClient, neon: FakeNeonAuth, clock: Clock
) -> None:
    old = bearer(neon.token())
    assert (await client.get("/api/v1/me", headers=old)).status_code == VERIFIED
    neon.kid = "rotated"
    clock.now += auth.JWKS_MAX_AGE_S + 1

    assert_problem(await client.get("/api/v1/me", headers=old), 401)


# --- Criterion 5: every /api/v1 route except health uses the current_user dependency ----------


async def test_every_non_health_route_resolves_current_user(
    app: FastAPI, client: AsyncClient
) -> None:
    # Override exactly `deps.current_user`: a route that reaches its handler without it (or
    # guards itself with some other dependency) does not hit the override.
    calls: list[str] = []

    async def fake_current_user() -> None:
        calls.append("hit")
        raise ProblemError(418, detail="current_user reached")

    app.dependency_overrides[deps.current_user] = fake_current_user
    paths = app.openapi()["paths"]
    protected = [
        (method, path)
        for path, operations in paths.items()
        if path.startswith("/api/v1") and path not in PUBLIC_PATHS
        for method in operations
    ]
    assert ("get", "/api/v1/me") in protected

    for method, path in protected:
        concrete = path.replace("{", "").replace("}", "")  # any value for path params
        calls.clear()
        response = await client.request(method.upper(), concrete)

        assert response.status_code == 418, f"{method.upper()} {path} skips current_user"
        assert calls == ["hit"]


async def test_health_routes_stay_public(app: FastAPI, client: AsyncClient) -> None:
    async def fake_current_user() -> None:
        raise ProblemError(418, detail="current_user reached")

    app.dependency_overrides[deps.current_user] = fake_current_user

    response = await client.get("/api/v1/healthz")

    assert response.status_code == 200
