"""Two `make be-migrate` runs at the same time against real Postgres (DRO-46)."""

import asyncio
import os

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text

from dbx.core.config import Settings
from dbx.core.db import get_engine
from tests.integration.conftest import ROOT, alembic_config

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

LOCK = 0x64627802  # _MIGRATIONS_LOCK in backend/migrations/env.py
WAITING = text(
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
    " AND classid = 0 AND objid = :key"
    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)


async def _migrate() -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        "make",
        "be-migrate",
        cwd=ROOT,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    return process.returncode, output.decode()


async def _two_runs_at_once() -> tuple[list[tuple[int | None, str]], str]:
    """Hold the lock until both runs wait for it, so that they really overlap."""
    engine = get_engine(Settings())
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": LOCK})
            # Otherwise the runs have nothing to do and prove nothing.
            assert await conn.scalar(text("SELECT to_regclass('users')")) is None
            await conn.commit()
            runs = [asyncio.create_task(_migrate()) for _ in range(2)]
            async with asyncio.timeout(60):
                while await conn.scalar(WAITING, {"key": LOCK}) != len(runs):
                    finished = [run.result() for run in runs if run.done()]
                    assert not finished, f"a run did not wait for the lock: {finished}"
                    await conn.commit()
                    await asyncio.sleep(0.1)
            await conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
            await conn.commit()
            async with asyncio.timeout(60):
                results = await asyncio.gather(*runs)
            version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            return results, str(version)
    finally:
        await engine.dispose()


def test_two_runs_at_once_both_succeed_and_migrate_once() -> None:
    config = alembic_config()
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    try:
        results, version = asyncio.run(_two_runs_at_once())
    finally:
        command.upgrade(config, "head")

    # Applied once: 0001 creates its tables unconditionally, so a second pass would exit non-zero.
    assert [code for code, _ in results] == [0, 0], results
    assert all("waiting for it" in output for _, output in results), results
    assert version == ScriptDirectory.from_config(config).get_current_head()
