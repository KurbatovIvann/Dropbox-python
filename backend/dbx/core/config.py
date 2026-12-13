"""Application settings, read from the environment (12-factor)."""

from functools import lru_cache
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The async driver the app uses (ADR-004). Plain `postgres(ql)://` DSNs are rewritten to it.
ASYNC_PG_SCHEME = "postgresql+asyncpg"
# libpq query options that asyncpg does not understand. `sslmode` is renamed to asyncpg's
# `ssl` (same values: disable/allow/prefer/require/verify-ca/verify-full); the rest are
# dropped because asyncpg has no equivalent (Neon adds `channel_binding=require`).
_LIBPQ_ONLY_PARAMS = frozenset({"channel_binding", "gssencmode", "target_session_attrs"})


def normalize_database_url(url: str) -> str:
    """Turn a libpq-style Postgres URL (what Neon and Vercel give) into an asyncpg one.

    `postgres://` and `postgresql://` become `postgresql+asyncpg://`; `sslmode` becomes `ssl`.
    URLs that already name a driver (`postgresql+asyncpg://...`) keep their scheme. Empty
    stays empty (= not configured).
    """
    if not url:
        return url
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in {"postgres", "postgresql"}:
        scheme = ASYNC_PG_SCHEME
    query: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key in _LIBPQ_ONLY_PARAMS:
            continue
        query.append(("ssl" if key == "sslmode" else key, value))
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set via a `DBX_`-prefixed env var."""

    model_config = SettingsConfigDict(
        env_prefix="DBX_", env_file=".env", extra="ignore", populate_by_name=True
    )

    app_name: str = "Dropbox-python"
    environment: str = "local"
    # Postgres DSN. Empty = not configured. `DBX_DATABASE_URL` wins; otherwise the
    # `DATABASE_URL` that the Neon-Managed Vercel integration sets (pooled, libpq style)
    # is used. Either form is normalised to postgresql+asyncpg:// (DRO-19).
    database_url: str = Field(
        default="", validation_alias=AliasChoices("DBX_DATABASE_URL", "DATABASE_URL")
    )
    # S3-compatible endpoint (R2 in the cloud, MinIO locally). Empty = not configured.
    storage_endpoint_url: str = ""
    # Timeout for each readiness probe, in seconds.
    readiness_timeout_s: float = Field(default=2.0, gt=0)
    # Built SPA (Vite output), relative to the working directory. Served by app.frontend()
    # when it exists; on Vercel the files are promoted to the CDN at build time (DRO-12).
    frontend_dir: str = "web/dist"

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, value: str) -> str:
        return normalize_database_url(value)


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (cached; override in tests via dependency_overrides)."""
    return Settings()
