"""Application settings, read from the environment (12-factor)."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field can be set via a `DBX_`-prefixed env var."""

    model_config = SettingsConfigDict(env_prefix="DBX_", env_file=".env", extra="ignore")

    app_name: str = "Dropbox-python"
    environment: str = "local"
    # Postgres DSN, e.g. postgresql+asyncpg://user:pass@host:5432/db. Empty = not configured.
    database_url: str = ""
    # S3-compatible endpoint (R2 in the cloud, MinIO locally). Empty = not configured.
    storage_endpoint_url: str = ""
    # Timeout for each readiness probe, in seconds.
    readiness_timeout_s: float = Field(default=2.0, gt=0)
    # Built SPA (Vite output), relative to the working directory. Served by app.frontend()
    # when it exists; on Vercel the files are promoted to the CDN at build time (DRO-12).
    frontend_dir: str = "web/dist"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (cached; override in tests via dependency_overrides)."""
    return Settings()
