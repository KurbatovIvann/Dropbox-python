"""QA acceptance tests for DRO-23 (written from the spec, not the code).

HTTP-level checks that need no database: the 401 matrix, the 403 shape, allowlist parsing,
JWKS caching through the API and the route-table guard. The users-row criteria are in
`integration/test_me_acceptance.py`.
"""

import asyncio
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.api import deps
from dbx.core import auth
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.core.problems import ProblemError
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth

UNREACHABLE_DB = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"
PUBLIC_PATHS = {
    "/api/v1/healthz",
    "/api/v1/readyz",
    "/api/v1/public/links/{token}",
    "/api/v1/public/links/{token}/download",
    "/api/v1/public/links/{token}/report",
}
NOT_INVITED = "mallory@example.com"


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
        allowed_emails="alice@example.com",
    )
    return fake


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


# --- Criterion 3: email not on the allowlist -> 403 problem+json ------------------------------


async def test_not_invited_email_is_403_problem(client: AsyncClient, neon: FakeNeonAuth) -> None:
    response = await client.get("/api/v1/me", headers=bearer(neon.token(email=NOT_INVITED)))

    assert_problem(response, 403)
    assert "www-authenticate" not in response.headers


async def test_empty_allowlist_rejects_everyone(
    app: FastAPI, client: AsyncClient, neon: FakeNeonAuth
) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url=UNREACHABLE_DB,
        auth_jwks_url=JWKS_URL,
        auth_issuer=ISSUER,
        auth_audience=AUDIENCE,
        allowed_emails="",
    )

    response = await client.get("/api/v1/me", headers=bearer(neon.token()))

    assert_problem(response, 403)


def test_allowed_emails_env_is_comma_separated_and_case_insensitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DBX_ALLOWED_EMAILS", " Alice@Example.com ,, BOB@example.ORG ,")

    settings = Settings(_env_file=None)

    assert settings.allowed_email_set == {"alice@example.com", "bob@example.org"}


def test_allowlist_entry_does_not_match_by_substring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBX_ALLOWED_EMAILS", "alice@example.com")

    allowed = Settings(_env_file=None).allowed_email_set

    assert "ice@example.com" not in allowed
    assert "alice@example.co" not in allowed


# --- Criterion 4: JWKS fetched once; unknown kid -> one rate-limited refresh ------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Clock]:
    fake = Clock()
    # Only the auth module's clock: asyncio keeps the real one.
    monkeypatch.setattr("dbx.core.auth.time", SimpleNamespace(monotonic=fake.monotonic))
    yield fake


async def test_jwks_is_fetched_once_across_many_api_requests(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    # A not-invited email gets past verification and stops before the database.
    headers = bearer(neon.token(email=NOT_INVITED))

    for _ in range(10):
        assert (await client.get("/api/v1/me", headers=headers)).status_code == 403

    assert neon.fetches == 1


async def test_concurrent_first_requests_fetch_the_jwks_once(
    client: AsyncClient, neon: FakeNeonAuth
) -> None:
    headers = bearer(neon.token(email=NOT_INVITED))

    responses = await asyncio.gather(
        *(client.get("/api/v1/me", headers=headers) for _ in range(20))
    )

    assert [r.status_code for r in responses] == [403] * 20
    assert neon.fetches == 1


async def test_unknown_kid_triggers_one_rate_limited_refresh(
    client: AsyncClient, neon: FakeNeonAuth, clock: Clock
) -> None:
    good = bearer(neon.token(email=NOT_INVITED))
    forged = bearer(neon.token(kid="forged", email=NOT_INVITED))
    assert (await client.get("/api/v1/me", headers=good)).status_code == 403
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

    # Known kids never refresh.
    clock.now += 1
    for _ in range(5):
        assert (await client.get("/api/v1/me", headers=good)).status_code == 403
    assert neon.fetches == 2


async def test_rotated_key_is_accepted_after_one_refresh(
    client: AsyncClient, neon: FakeNeonAuth, clock: Clock
) -> None:
    assert (
        await client.get("/api/v1/me", headers=bearer(neon.token(email=NOT_INVITED)))
    ).status_code == 403
    neon.kid = "rotated"
    clock.now += auth.JWKS_MIN_REFRESH_S + 1

    response = await client.get("/api/v1/me", headers=bearer(neon.token(email=NOT_INVITED)))

    assert response.status_code == 403  # verified with the new key, then allowlist-checked
    assert neon.fetches == 2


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
