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


class FakeClock:
    """Stands in for the `time` module of `dbx.core.auth`."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(auth, "time", fake)
    return fake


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


async def test_keys_are_trusted_without_a_fetch_for_an_hour(
    neon: FakeNeonAuth, clock: FakeClock
) -> None:
    verifier = neon.verifier()
    await verifier.verify(neon.token())

    clock.now += auth.JWKS_MAX_AGE_S
    await verifier.verify(neon.token())
    assert neon.fetches == 1

    clock.now += 1
    await verifier.verify(neon.token())
    assert neon.fetches == 2

    await verifier.verify(neon.token())
    assert neon.fetches == 2  # the hour starts again


async def test_withdrawn_key_is_refused_after_an_hour(neon: FakeNeonAuth, clock: FakeClock) -> None:
    verifier = neon.verifier()
    old_token = neon.token()
    await verifier.verify(old_token)
    neon.kid = "rotated"

    clock.now += auth.JWKS_MAX_AGE_S + 1
    with pytest.raises(InvalidTokenError, match="unknown signing key"):
        await verifier.verify(old_token)

    assert (await verifier.verify(neon.token())).sub == "user-1"
    assert neon.fetches == 2


async def test_old_keys_survive_an_outage_and_are_retried_at_the_retry_interval(
    neon: FakeNeonAuth, clock: FakeClock
) -> None:
    verifier = neon.verifier()
    old_token = neon.token()
    await verifier.verify(old_token)
    neon.fail = True
    clock.now += auth.JWKS_MAX_AGE_S + 1

    for _ in range(3):
        assert (await verifier.verify(old_token)).sub == "user-1"
    assert neon.fetches == 2

    clock.now += auth.JWKS_RETRY_S - 1
    await verifier.verify(old_token)
    assert neon.fetches == 2

    clock.now += 1
    await verifier.verify(old_token)
    assert neon.fetches == 3

    # A failed fetch does not make the keys fresh: the withdrawal counts once the server is back.
    neon.fail = False
    neon.kid = "rotated"
    clock.now += auth.JWKS_RETRY_S
    with pytest.raises(InvalidTokenError, match="unknown signing key"):
        await verifier.verify(old_token)
    assert neon.fetches == 4


@pytest.mark.parametrize("body", [[], None, {}, {"keys": None}, {"keys": []}])
async def test_an_answer_without_keys_counts_as_a_failed_fetch(
    neon: FakeNeonAuth, clock: FakeClock, body: object
) -> None:
    answers = [neon.jwks(), body]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=answers.pop(0)))
    async with httpx.AsyncClient(transport=transport) as client:
        cache = JwksCache(JWKS_URL, client=client)
        key = await cache.get(neon.kid)
        clock.now += auth.JWKS_MAX_AGE_S + 1

        assert await cache.get(neon.kid) is key
        assert await cache.get(neon.kid) is key  # a third fetch would find no answer

    assert answers == []


@pytest.mark.parametrize("fail", [False, True], ids=["answers", "outage"])
async def test_many_requests_with_old_keys_cause_one_fetch(
    neon: FakeNeonAuth, clock: FakeClock, fail: bool
) -> None:
    fetches = 0

    async def answer(request: httpx.Request) -> httpx.Response:
        nonlocal fetches
        fetches += 1
        await asyncio.sleep(0)  # let the other requests reach the lock
        return httpx.Response(500 if fail and fetches > 1 else 200, json=neon.jwks())

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        cache = JwksCache(JWKS_URL, client=client)
        await cache.get(neon.kid)
        clock.now += auth.JWKS_MAX_AGE_S + 1

        await asyncio.gather(*(cache.get(neon.kid) for _ in range(20)))

    assert fetches == 2


@pytest.mark.parametrize(
    ("url", "iss", "aud"),
    [("", ISSUER, AUDIENCE), (JWKS_URL, "", AUDIENCE), (JWKS_URL, ISSUER, "")],
)
def test_verifier_needs_full_configuration(url: str, iss: str, aud: str) -> None:
    with pytest.raises(AuthNotConfiguredError):
        get_verifier(url, iss, aud)


def test_verifier_is_reused_per_configuration() -> None:
    assert get_verifier(JWKS_URL, ISSUER, AUDIENCE) is get_verifier(JWKS_URL, ISSUER, AUDIENCE)
