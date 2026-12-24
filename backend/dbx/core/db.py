"""Async SQLAlchemy engine and sessions (ADR-004: Neon pooled URL, asyncpg, NullPool)."""

from functools import lru_cache

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from dbx.core.config import Settings
from dbx.core.errors import UnavailableError


@lru_cache(maxsize=4)
def _engine_for(url: str) -> AsyncEngine:
    # NullPool: a serverless function must not hold connections between invocations; Neon's
    # pooler (PgBouncer, transaction mode) does the pooling. asyncpg's prepared-statement cache
    # does not survive transaction pooling, so it is turned off.
    return create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"statement_cache_size": 0},
    )


def get_engine(settings: Settings) -> AsyncEngine:
    """The process-wide engine for the configured URL (one per distinct URL)."""
    if not settings.database_url:
        raise UnavailableError("The database is not configured.")
    return _engine_for(settings.database_url)


def new_session(settings: Settings) -> AsyncSession:
    """A session to use in `async with`; whoever uses it commits."""
    return AsyncSession(get_engine(settings), expire_on_commit=False)
