"""Alembic environment: async engine, metadata from dbx.repositories.models.

Migrations are expand-only (ADR-007): add tables, columns and indexes; never drop or rename a
column with data here. Destructive steps go to backend/migrations/contract/ (tier critical).
"""

import asyncio
import os
import sys

from alembic import context
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from dbx.core.config import Settings, normalize_database_url
from dbx.repositories.models import Base

target_metadata = Base.metadata


# Environments where migrating with the app's own URL is fine (no separate DDL role).
_APP_URL_ENVIRONMENTS = frozenset({"local", "ci"})

# Key of the session-level advisory lock that lets one Alembic run at a time use a database.
_MIGRATIONS_LOCK = 0x64627802


def migrations_url() -> str:
    """DBX_MIGRATIONS_DATABASE_URL (direct URL, DDL role, ADR-007).

    Only local and CI may fall back to the app's URL: elsewhere the app URL is pooled and
    should belong to the DML-only role, so a missing migrations URL is an error.
    """
    url = os.environ.get("DBX_MIGRATIONS_DATABASE_URL", "")
    if not url:
        settings = Settings()
        if settings.environment not in _APP_URL_ENVIRONMENTS:
            raise SystemExit(f"Set DBX_MIGRATIONS_DATABASE_URL ({settings.environment=})")
        url = settings.database_url
    if not url:
        raise SystemExit("Set DBX_MIGRATIONS_DATABASE_URL or DBX_DATABASE_URL")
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
    """`alembic upgrade head --sql`: print the SQL without a database (only the dialect)."""
    _configure(url="postgresql+asyncpg://")
    with context.begin_transaction():
        context.run_migrations()


def _run_sync(connection: Connection) -> None:
    # Two builds of one preview can migrate the same database at once (DRO-46): the second waits
    # here, then finds nothing left to do. The lock belongs to the session, so it outlives the
    # transaction of each migration and goes when run_online closes the connection, also after a
    # failure. The commit ends the transaction this statement opened: Alembic would otherwise
    # treat it as the caller's and never commit the migrations.
    # A `CREATE INDEX CONCURRENTLY` would deadlock with a run that waits here: it waits for every
    # older snapshot, and the waiting statement holds one. Before adding one, poll with the `try`
    # form instead of waiting.
    key = {"key": _MIGRATIONS_LOCK}
    if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), key):
        sys.stderr.write("Another migration of this database is running; waiting for it.\n")
        connection.execute(text("SELECT pg_advisory_lock(:key)"), key)
    connection.commit()
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    # Same as the app engine: no asyncpg statement cache, in case the URL is pooled.
    engine = create_async_engine(
        migrations_url(), poolclass=NullPool, connect_args={"statement_cache_size": 0}
    )
    async with engine.connect() as connection:
        await connection.run_sync(_run_sync)
    await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
