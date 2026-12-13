"""Alembic environment: async engine, metadata from dbx.repositories.models.

Migrations are expand-only (ADR-007): add tables, columns and indexes; never drop or rename a
column with data here. Destructive steps go to backend/migrations/contract/ (tier critical).
"""

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from dbx.core.config import Settings, normalize_database_url
from dbx.repositories.models import Base

target_metadata = Base.metadata


def migrations_url() -> str:
    """DBX_MIGRATIONS_DATABASE_URL (direct URL, DDL role) wins; else the app's URL."""
    url = os.environ.get("DBX_MIGRATIONS_DATABASE_URL") or Settings().database_url
    if not url:
        raise SystemExit("Set DBX_MIGRATIONS_DATABASE_URL or DBX_DATABASE_URL / DATABASE_URL")
    return normalize_database_url(url)


def _configure(connection: Connection | None = None, url: str | None = None) -> None:
    context.configure(
        connection=connection,
        url=url,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        transaction_per_migration=True,
    )


def run_offline() -> None:
    """`alembic upgrade head --sql`: print the SQL without a database."""
    _configure(url=migrations_url())
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_async_engine(migrations_url(), poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync)
    await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
