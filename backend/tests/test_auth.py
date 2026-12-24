"""JWT verification against a JWKS (DRO-23, ADR-006)."""

import asyncio
import time
from typing import Any

import httpx
import jwt
import pytest

from dbx.core import auth
from dbx.core.auth import (
    AuthNotConfiguredError,
    AuthUnavailableError,
    Claims,
    InvalidTokenError,
    JwksCache,
    get_verifier,
)
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth


@pytest.fixture
def neon() -> FakeNeonAuth:
    return FakeNeonAuth()


async def test_valid_token_gives_claims(neon: FakeNeonAuth) -> None:
    claims = await neon.verifier().verify(neon.token())

    assert claims == Claims(sub="user-1", email="alice@example.com", email_verified=True)


async def test_missing_email_verified_claim_means_unverified(neon: FakeNeonAuth) -> None:
    claims = await neon.verifier().verify(neon.token(emailVerified=None))

    assert claims.email_verified is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 120},  # expired beyond leeway
        {"iss": "https://evil.example"},
        {"aud": "https://evil.example"},
        {"exp": None},
        {"iat": None},
        {"sub": None},
        {"sub": ""},
        {"email": None},
        {"aud": None},
    ],
    ids=["expired", "iss", "aud", "no-exp", "no-iat", "no-sub", "empty-sub", "no-email", "no-aud"],
)
async def test_bad_claims_are_rejected(neon: FakeNeonAuth, overrides: dict[str, Any]) -> None:
    with pytest.raises(InvalidTokenError):
        await neon.verifier().verify(neon.token(**overrides))


async def test_signature_from_another_key_is_rejected(neon: FakeNeonAuth) -> None:
    impostor = FakeNeonAuth(kid=neon.kid)  # same kid, different key

    with pytest.raises(InvalidTokenError):
        await neon.verifier().verify(impostor.token())


async def test_alg_none_is_rejected(neon: FakeNeonAuth) -> None:
    token = jwt.encode({"sub": "x", "email": "a@b.c"}, key="", algorithm="none")

    with pytest.raises(InvalidTokenError, match="algorithm"):
        await neon.verifier().verify(token)


async def test_hs256_signed_with_the_public_key_is_rejected(neon: FakeNeonAuth) -> None:
    # Classic key confusion: HMAC "signed" with the public JWK as the secret.
    secret = str(neon.jwks()["keys"][0]["x"]).encode()
    token = jwt.encode(
        {"sub": "x", "email": "a@b.c", "iss": ISSUER, "aud": AUDIENCE},
        secret,
        algorithm="HS256",
        headers={"kid": neon.kid},
    )

    with pytest.raises(InvalidTokenError, match="algorithm"):
        await neon.verifier().verify(token)


@pytest.mark.parametrize("token", ["", "not-a-jwt", "a.b.c"])
async def test_malformed_tokens_are_rejected(neon: FakeNeonAuth, token: str) -> None:
    with pytest.raises(InvalidTokenError):
        await neon.verifier().verify(token)


async def test_token_without_kid_is_rejected(neon: FakeNeonAuth) -> None:
    token = jwt.encode({"sub": "x"}, neon.key, algorithm="EdDSA")

    with pytest.raises(InvalidTokenError, match="key id"):
        await neon.verifier().verify(token)


async def test_jwks_is_fetched_once_for_many_requests(neon: FakeNeonAuth) -> None:
    verifier = neon.verifier()

    for _ in range(5):
        await verifier.verify(neon.token())

    assert neon.fetches == 1


async def test_unknown_kid_refreshes_at_most_once_per_interval(neon: FakeNeonAuth) -> None:
    verifier = neon.verifier()
    await verifier.verify(neon.token())

    for _ in range(5):
        with pytest.raises(InvalidTokenError, match="unknown signing key"):
            await verifier.verify(neon.token(kid="forged"))

    assert neon.fetches == 1  # the first fetch was < JWKS_MIN_REFRESH_S ago


async def test_rotated_key_is_picked_up_after_the_interval(
    neon: FakeNeonAuth, monkeypatch: pytest.MonkeyPatch
) -> None:
    verifier = neon.verifier()
    await verifier.verify(neon.token())
    neon.kid = "rotated"
    monkeypatch.setattr(auth, "JWKS_MIN_REFRESH_S", 0.0)

    claims = await verifier.verify(neon.token())

    assert claims.sub == "user-1"
    assert neon.fetches == 2


async def test_jwks_outage_keeps_known_keys(
    neon: FakeNeonAuth, monkeypatch: pytest.MonkeyPatch
) -> None:
    verifier = neon.verifier()
    await verifier.verify(neon.token())
    neon.fail = True
    monkeypatch.setattr(auth, "JWKS_MIN_REFRESH_S", 0.0)

    with pytest.raises(InvalidTokenError):
        await verifier.verify(neon.token(kid="new"))
    assert (await verifier.verify(neon.token())).sub == "user-1"


async def test_jwks_outage_at_the_start_is_not_the_users_fault(neon: FakeNeonAuth) -> None:
    verifier = neon.verifier()
    neon.fail = True

    for _ in range(3):
        with pytest.raises(AuthUnavailableError):
            await verifier.verify(neon.token())

    assert neon.fetches == 1  # a burst of requests does not become a burst of fetches


async def test_requests_that_waited_for_a_hanging_fetch_do_not_repeat_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetches = 0

    async def hang(request: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        await asyncio.sleep(0.15)  # the timeout, as long as the wait before the next try
        raise httpx.ReadTimeout("no answer", request=request)

    monkeypatch.setattr(auth, "JWKS_RETRY_S", 0.1)
    async with httpx.AsyncClient(transport=httpx.MockTransport(hang)) as client:
        cache = JwksCache(JWKS_URL, client=client)
        results = await asyncio.gather(
            *(cache.get("key-1") for _ in range(5)), return_exceptions=True
        )

    assert [type(result) for result in results] == [AuthUnavailableError] * 5
    assert fetches == 1


async def test_after_a_failed_fetch_the_next_try_comes_soon(
    neon: FakeNeonAuth, monkeypatch: pytest.MonkeyPatch
) -> None:
    verifier = neon.verifier()
    neon.fail = True
    with pytest.raises(AuthUnavailableError):
        await verifier.verify(neon.token())
    neon.fail = False
    monkeypatch.setattr(auth, "JWKS_RETRY_S", 0.0)

    assert (await verifier.verify(neon.token())).sub == "user-1"


@pytest.mark.parametrize(
    ("url", "iss", "aud"),
    [("", ISSUER, AUDIENCE), (JWKS_URL, "", AUDIENCE), (JWKS_URL, ISSUER, "")],
)
def test_verifier_needs_full_configuration(url: str, iss: str, aud: str) -> None:
    with pytest.raises(AuthNotConfiguredError):
        get_verifier(url, iss, aud)


def test_verifier_is_reused_per_configuration() -> None:
    assert get_verifier(JWKS_URL, ISSUER, AUDIENCE) is get_verifier(JWKS_URL, ISSUER, AUDIENCE)
