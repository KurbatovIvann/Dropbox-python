"""Acceptance tests for DRO-24: preview builds migrate their own database, nothing else does.

Derived from the issue's "Done when", not from the implementation. Each test runs the real
Vercel build step (`bash scripts/deploy/preview-migrate.sh`, the first command of
vercel.json's buildCommand) with the real `make` and `uv`, against a scratch Postgres database
created for that test. The live-preview criterion (`/readyz` green on a real Vercel preview)
is checked on the deployed preview, not here.
"""

import asyncio
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from dbx.core.config import Settings, normalize_database_url
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

ROOT = Path(__file__).resolve().parents[3]
BASH = shutil.which("bash") or "/bin/bash"
# What the Neon integration's pooled URL would be: unusable here, so a run that used it fails.
UNUSABLE_POOLED = "postgresql://nobody:wrong@127.0.0.1:1/not_the_preview_db"


def _admin_url() -> str:
    return normalize_database_url(Settings().database_url)


async def _admin(sql: str) -> None:
    engine = create_async_engine(_admin_url(), isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(sql))
    await engine.dispose()


async def _query(db_url: str, sql: str) -> list[tuple[object, ...]]:
    engine = create_async_engine(normalize_database_url(db_url))
    async with engine.connect() as conn:
        rows = [tuple(row) for row in (await conn.execute(text(sql))).all()]
    await engine.dispose()
    return rows


async def _execute(db_url: str, sql: str) -> None:
    engine = create_async_engine(normalize_database_url(db_url))
    async with engine.begin() as conn:
        await conn.execute(text(sql))
    await engine.dispose()


@pytest.fixture
def preview_db() -> Iterator[str]:
    """A fresh, empty database standing in for this preview's Neon branch (libpq URL)."""
    name = f"dro24_{uuid.uuid4().hex[:12]}"
    asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    url = make_url(_admin_url()).set(drivername="postgresql", database=name)
    yield url.render_as_string(hide_password=False)
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _tables(db_url: str) -> set[str]:
    rows = asyncio.run(
        _query(db_url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    return {str(row[0]) for row in rows}


def _build_step(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run the build step as Vercel does: from the repo root, with only the build's env."""
    base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(tmp_path))}
    for name in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR"):
        if name in os.environ:
            base[name] = os.environ[name]
    base["TMPDIR"] = str(tmp_path)
    return subprocess.run(  # noqa: S603 - fixed argv, test-only environment
        [BASH, "scripts/deploy/preview-migrate.sh"],
        cwd=ROOT,
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


def _head() -> str:
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    assert head is not None
    return head


def test_preview_build_migrates_its_branch_to_head_with_the_direct_url(
    tmp_path: Path, preview_db: str
) -> None:
    """Given a preview build, Then `alembic upgrade head` runs on its DB via the direct URL."""
    result = _build_step(
        tmp_path,
        VERCEL_ENV="preview",
        DATABASE_URL_UNPOOLED=preview_db,
        DATABASE_URL=UNUSABLE_POOLED,
        DBX_DATABASE_URL=UNUSABLE_POOLED,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    # `make be-migrate` is the path: make echoes the recipe it runs.
    assert "alembic upgrade head" in output
    rows = asyncio.run(_query(preview_db, "SELECT version_num FROM alembic_version"))
    assert rows == [(_head(),)]
    assert {"users", "nodes"} <= _tables(preview_db)


def test_preview_build_is_idempotent_on_an_already_migrated_branch(
    tmp_path: Path, preview_db: str
) -> None:
    """A second preview build of the same PR (same Neon branch) succeeds and stays at head."""
    for _ in range(2):
        result = _build_step(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=preview_db)
        assert result.returncode == 0, result.stdout + result.stderr
    rows = asyncio.run(_query(preview_db, "SELECT version_num FROM alembic_version"))
    assert rows == [(_head(),)]


def test_failing_migration_fails_the_build_with_the_alembic_error(
    tmp_path: Path, preview_db: str
) -> None:
    """Given a migration fails, Then the build step fails with the Alembic error in its log."""
    # The first migration creates `users`; a conflicting table makes it fail for real.
    asyncio.run(_execute(preview_db, "CREATE TABLE users (id int)"))
    result = _build_step(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=preview_db)
    log = result.stdout + result.stderr
    assert result.returncode != 0
    assert 'relation "users" already exists' in log
    assert "alembic" in log
    # Nothing is recorded as applied: the next build retries the failed migration.
    if "alembic_version" in _tables(preview_db):
        assert asyncio.run(_query(preview_db, "SELECT version_num FROM alembic_version")) == []


@pytest.mark.parametrize("vercel_env", ["production", "development", None])
def test_non_preview_builds_never_migrate(
    tmp_path: Path, preview_db: str, vercel_env: str | None
) -> None:
    """Production (and any non-preview) builds never migrate from this path."""
    env = {"DATABASE_URL_UNPOOLED": preview_db, "DBX_MIGRATIONS_DATABASE_URL": preview_db}
    if vercel_env is not None:
        env["VERCEL_ENV"] = vercel_env
    result = _build_step(tmp_path, **env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _tables(preview_db) == set()
