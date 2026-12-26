"""Neon Auth JWT verification (ADR-006): EdDSA signature via a cached JWKS, `exp`, `iss`, `aud`.

Only the cryptographic check lives here. The users row and the limits on new accounts are the
service layer's job (`dbx.services.users`).
"""

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import PyJWK

ALGORITHMS = ["EdDSA"]  # Neon Auth signs with Ed25519; anything else is refused.
JWKS_TIMEOUT_S = 5.0
# An unknown `kid` refreshes the JWKS at most this often, so forged kids cannot make every
# request fetch the JWKS. After a failed fetch the wait is short: nobody can sign in meanwhile.
JWKS_MIN_REFRESH_S = 60.0
JWKS_RETRY_S = 5.0
# Older keys are fetched again before use, so a key the auth server has withdrawn stops working.
JWKS_MAX_AGE_S = 3600.0
LEEWAY_S = 30


class InvalidTokenError(Exception):
    """The token is missing, malformed, expired or not ours."""


class AuthNotConfiguredError(Exception):
    """No JWKS URL, issuer or audience configured."""


class AuthUnavailableError(Exception):
    """The signing keys could not be fetched, so no token can be checked."""


@dataclass(frozen=True, slots=True)
class Claims:
    sub: str
    email: str
    email_verified: bool


class JwksCache:
    """Keys by `kid`, refreshed for an unknown `kid` or when they are old (rate-limited)."""

    def __init__(self, url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._url = url
        self._client = client
        self._keys: dict[str, PyJWK] = {}
        self._tried_at = float("-inf")  # the last fetch, also a failed one
        self._loaded_at = float("-inf")  # the fetch that gave the current keys
        self._failed = False
        self._lock = asyncio.Lock()

    async def get(self, kid: str) -> PyJWK:
        if self._is_current(kid):
            return self._keys[kid]
        async with self._lock:
            wait = JWKS_RETRY_S if self._failed else JWKS_MIN_REFRESH_S
            if not self._is_current(kid) and time.monotonic() - self._tried_at >= wait:
                await self._refresh()
                # From the end of the fetch: one that hangs outlasts the wait, and everybody
                # queued on the lock would start another.
                self._tried_at = time.monotonic()
                if not self._failed:
                    self._loaded_at = self._tried_at
        if not self._keys:
            raise AuthUnavailableError("no signing keys")
        if kid not in self._keys:
            raise InvalidTokenError("unknown signing key")
        return self._keys[kid]

    def _is_current(self, kid: str) -> bool:
        return kid in self._keys and time.monotonic() - self._loaded_at <= JWKS_MAX_AGE_S

    async def _refresh(self) -> None:
        """Replace the keys. When that fails the old ones stay, so known users stay signed in."""
        self._failed = True
        try:
            if self._client is not None:
                response = await self._client.get(self._url, timeout=JWKS_TIMEOUT_S)
            else:
                async with httpx.AsyncClient() as client:
                    response = await client.get(self._url, timeout=JWKS_TIMEOUT_S)
            response.raise_for_status()
            body: Any = response.json()
        except (httpx.HTTPError, ValueError):
            return
        if not isinstance(body, dict) or not isinstance(body.get("keys"), list):
            return
        keys: dict[str, PyJWK] = {}
        for jwk in body["keys"]:
            if not isinstance(jwk, dict) or "kid" not in jwk:
                continue
            try:
                keys[str(jwk["kid"])] = PyJWK(jwk)
            except jwt.PyJWTError:
                continue
        if keys:
            self._keys = keys
            self._failed = False


class TokenVerifier:
    def __init__(self, jwks: JwksCache, *, issuer: str, audience: str) -> None:
        self._jwks = jwks
        self._issuer = issuer
        self._audience = audience

    async def verify(self, token: str) -> Claims:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidTokenError("malformed token") from exc
        if header.get("alg") not in ALGORITHMS:
            raise InvalidTokenError("unsupported algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise InvalidTokenError("token has no key id")
        key = await self._jwks.get(kid)
        try:
            payload = jwt.decode(
                token,
                key=key.key,
                algorithms=ALGORITHMS,
                issuer=self._issuer,
                audience=self._audience,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError("invalid token") from exc
        sub, email = payload.get("sub"), payload.get("email")
        if not isinstance(sub, str) or not sub or not isinstance(email, str) or not email:
            raise InvalidTokenError("token lacks sub or email")
        return Claims(sub=sub, email=email, email_verified=payload.get("emailVerified") is True)


_verifiers: dict[tuple[str, str, str], TokenVerifier] = {}


def get_verifier(jwks_url: str, issuer: str, audience: str) -> TokenVerifier:
    """One verifier (and JWKS cache) per configuration, kept for the process lifetime."""
    if not (jwks_url and issuer and audience):
        raise AuthNotConfiguredError("DBX_AUTH_JWKS_URL, DBX_AUTH_ISSUER, DBX_AUTH_AUDIENCE")
    key = (jwks_url, issuer, audience)
    if key not in _verifiers:
        _verifiers[key] = TokenVerifier(JwksCache(jwks_url), issuer=issuer, audience=audience)
    return _verifiers[key]
