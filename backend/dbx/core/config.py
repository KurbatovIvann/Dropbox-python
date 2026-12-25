"""Application settings, read from the environment (12-factor)."""

from datetime import timedelta
from functools import lru_cache
from typing import Self
from urllib.parse import parse_qsl, urlencode

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The async driver the app uses (ADR-004). Plain `postgres(ql)://` DSNs are rewritten to it.
ASYNC_PG_SCHEME = "postgresql+asyncpg"
_LIBPQ_SCHEMES = ("postgres://", "postgresql://")
# libpq query options that asyncpg does not understand and has no equivalent for (Neon adds
# `channel_binding=require`). `sslmode` is renamed to asyncpg's `ssl`, which takes the same
# values (disable/allow/prefer/require/verify-ca/verify-full).
_LIBPQ_ONLY_PARAMS = frozenset({"channel_binding", "gssencmode"})


def normalize_database_url(url: str) -> str:
    """Turn a libpq-style Postgres URL (what Neon and Vercel give) into an asyncpg one.

    `postgres://` and `postgresql://` become `postgresql+asyncpg://`. For asyncpg URLs only,
    `sslmode` becomes `ssl` (an explicit `ssl` wins over `sslmode`) and libpq-only options are
    dropped. Everything else is kept byte for byte: URLs for other drivers, empty hosts (Unix
    sockets), percent-encoded credentials and a `#fragment`. Empty stays empty (= not
    configured).
    """
    for prefix in _LIBPQ_SCHEMES:
        if url.startswith(prefix):
            url = f"{ASYNC_PG_SCHEME}://{url.removeprefix(prefix)}"
            break
    if not url.startswith(f"{ASYNC_PG_SCHEME}://"):
        return url
    url, hash_sign, fragment = url.partition("#")
    base, sep, query = url.partition("?")
    if not sep:
        return f"{url}{hash_sign}{fragment}"
    pairs = parse_qsl(query, keep_blank_values=True)
    keys = {key for key, _ in pairs}
    if "sslmode" not in keys and not keys & _LIBPQ_ONLY_PARAMS:
        return f"{url}{hash_sign}{fragment}"
    kept = [
        ("ssl" if key == "sslmode" else key, value)
        for key, value in pairs
        if key not in _LIBPQ_ONLY_PARAMS and not (key == "sslmode" and "ssl" in keys)
    ]
    rebuilt = f"{base}?{urlencode(kept)}" if kept else base
    return f"{rebuilt}{hash_sign}{fragment}"


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set via a `DBX_`-prefixed env var."""

    # `populate_by_name` lets code (and tests) pass aliased fields by their field name, e.g.
    # `Settings(storage_access_key_id=...)`. Side effect: each aliased field is also read from
    # `DBX_<FIELD_NAME>`, so `DBX_NEON_DATABASE_URL` works as a second fallback name for
    # `DATABASE_URL`. Set `DBX_DATABASE_URL` or `DATABASE_URL`; the third name is not supported.
    model_config = SettingsConfigDict(
        env_prefix="DBX_", env_file=".env", extra="ignore", populate_by_name=True
    )

    app_name: str = "Komora API"
    environment: str = "local"
    # Postgres DSN. Empty = not configured. A non-empty `DBX_DATABASE_URL` (process env or
    # .env) wins; otherwise the `DATABASE_URL` that the Neon-Managed Vercel integration sets
    # (pooled, libpq style) is used. Either is normalised for asyncpg (DRO-19). It holds the
    # password, so it stays out of repr() (and so out of logs and tracebacks).
    database_url: str = Field(default="", repr=False)
    # Only the fallback source for `database_url`; read it from there, not from here.
    neon_database_url: str = Field(default="", validation_alias="DATABASE_URL", repr=False)
    # Neon Auth (ADR-006). The API verifies the EdDSA JWT itself against this JWKS; `iss` and
    # `aud` are both the Neon Auth URL's origin. Empty JWKS URL = auth not configured (503).
    auth_jwks_url: str = ""
    auth_issuer: str = ""
    auth_audience: str = ""
    # S3-compatible endpoint (R2 in the cloud, MinIO locally). Empty = not configured.
    storage_endpoint_url: str = ""
    # Object storage (ADR-004). Uploads and /readyz need endpoint, bucket and both keys; the
    # keys also read the names Cloudflare R2 docs use (a `DBX_` name wins).
    storage_bucket: str = ""
    storage_access_key_id: str = Field(
        default="",
        validation_alias=AliasChoices("DBX_STORAGE_ACCESS_KEY_ID", "R2_ACCESS_KEY_ID"),
    )
    storage_secret_access_key: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("DBX_STORAGE_SECRET_ACCESS_KEY", "R2_SECRET_ACCESS_KEY"),
    )
    # R2 takes `auto`; MinIO accepts any region.
    storage_region: str = "auto"
    # Timeout for each readiness probe, in seconds.
    readiness_timeout_s: float = Field(default=2.0, gt=0)
    # Stale-upload sweep (DRO-38): it handles uploads whose URL expired at least this many
    # hours ago, so this must outlast the slowest plausible PUT: a PUT that lands after its key
    # was swept is counted nowhere. Hence never below 24 (DRO-42). At most this many per run.
    sweep_min_age_hours: float = Field(default=24.0, ge=24)
    sweep_batch_size: int = Field(default=500, ge=1, le=10_000)
    # The API also does a small part of that cleanup itself, after a request (DRO-122). Turn it
    # off to investigate an incident on unchanged data.
    cleanup_on_request: bool = True
    # Error tracking (ADR-005). Empty = off. The release is the commit that Vercel deployed.
    sentry_dsn: str = Field(
        default="", validation_alias=AliasChoices("DBX_SENTRY_DSN", "SENTRY_DSN")
    )
    release: str | None = Field(
        default=None, validation_alias=AliasChoices("DBX_RELEASE", "VERCEL_GIT_COMMIT_SHA")
    )
    # Built SPA (Vite output), relative to the working directory. Served by app.frontend()
    # when it exists; on Vercel the files are promoted to the CDN at build time (DRO-12).
    frontend_dir: str = "web/dist"

    @property
    def sweep_min_age(self) -> timedelta:
        return timedelta(hours=self.sweep_min_age_hours)

    @property
    def storage_configured(self) -> bool:
        return all(
            (
                self.storage_endpoint_url,
                self.storage_bucket,
                self.storage_access_key_id,
                self.storage_secret_access_key.get_secret_value(),
            )
        )

    @model_validator(mode="after")
    def _resolve_database_url(self) -> Self:
        # Precedence is resolved here, after every source is merged: an alias list on one
        # field would let a process `DATABASE_URL` beat `DBX_DATABASE_URL` from .env.
        self.database_url = normalize_database_url(self.database_url or self.neon_database_url)
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (cached; override in tests via dependency_overrides)."""
    return Settings()
