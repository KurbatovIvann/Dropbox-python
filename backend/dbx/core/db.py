"""Async SQLAlchemy engine and sessions (ADR-004: Neon pooled URL, asyncpg, NullPool)."""

from collections.abc import AsyncGenerator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from dbx.core.config import Settings, get_settings
from dbx.core.problems import ProblemError


class DatabaseNotConfiguredError(ProblemError):
    """Raised when code needs the database but no URL is set (503 problem+json)."""

    def __init__(self, detail: str = "The database is not configured.") -> None:
        super().__init__(503, detail=detail)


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


def get_engine(settings: Annotated[Settings, Depends(get_settings)]) -> AsyncEngine:
    """The process-wide engine for the configured URL (one per distinct URL)."""
    if not settings.database_url:
        raise DatabaseNotConfiguredError
    return _engine_for(settings.database_url)


async def get_session(
    engine: Annotated[AsyncEngine, Depends(get_engine)],
) -> AsyncGenerator[AsyncSession]:
    """FastAPI dependency: one session per request; the caller commits."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
