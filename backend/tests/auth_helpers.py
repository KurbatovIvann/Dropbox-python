"""Test helpers: an Ed25519 key pair, a JWKS served by httpx.MockTransport, token minting."""

import time
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from dbx.core.auth import JwksCache, TokenVerifier

ISSUER = "https://ep-test.neonauth.example.tech"
AUDIENCE = ISSUER
JWKS_URL = f"{ISSUER}/neondb/auth/.well-known/jwks.json"
KID = "test-key-1"


class FakeNeonAuth:
    """Signs tokens like Neon Auth and serves the matching JWKS; counts JWKS fetches."""

    def __init__(self, kid: str = KID) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.kid = kid
        self.fetches = 0
        self.fail = False

    def jwks(self) -> dict[str, Any]:
        jwk = jwt.algorithms.OKPAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": self.kid, "alg": "EdDSA", "use": "sig"}]}

    def client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.fetches += 1
            if self.fail:
                return httpx.Response(500)
            return httpx.Response(200, json=self.jwks())

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def verifier(self) -> TokenVerifier:
        return TokenVerifier(
            JwksCache(JWKS_URL, client=self.client()), issuer=ISSUER, audience=AUDIENCE
        )

    def token(self, *, kid: str | None = None, **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": "user-1",
            "email": "alice@example.com",
            "emailVerified": True,
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + 900,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers={"kid": kid or self.kid})
