"""Migration 0003 against real Postgres: DML grants for `dbx_app`, no DDL (DRO-20).

The test creates `dbx_app` (NOLOGIN) when the database lacks it, migrates as the owner role
from DBX_DATABASE_URL, and reads privileges back with has_*_privilege.
"""

import asyncio
import os
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import text

from dbx.core.config import Settings
from dbx.core.db import get_engine
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

DML = ("SELECT", "INSERT", "UPDATE", "DELETE")


def _sql(*statements: str) -> list[object]:
    async def go() -> list[object]:
        engine = get_engine(Settings())
        out: list[object] = []
        async with engine.begin() as conn:
            for statement in statements:
                result = await conn.execute(text(statement))
                out.append(result.scalar() if result.returns_rows else None)
        await engine.dispose()
        return out

    return asyncio.run(go())


def _table_privileges(table: str) -> dict[str, object]:
    values = _sql(*(f"SELECT has_table_privilege('dbx_app', '{table}', '{p}')" for p in DML))
    return dict(zip(DML, values, strict=True))


@pytest.fixture
def app_role() -> Iterator[None]:
    """`dbx_app` exists and 0003 ran after it; dropped afterwards only if the test created it."""
    (existed,) = _sql("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dbx_app')")
    if not existed:
        _sql("CREATE ROLE dbx_app NOLOGIN")
    command.upgrade(alembic_config(), "head")
    command.downgrade(alembic_config(), "0002")
    command.upgrade(alembic_config(), "head")
    yield
    command.downgrade(alembic_config(), "0002")
    _sql("DROP TABLE IF EXISTS grants_probe")
    if not existed:
        _sql("DROP OWNED BY dbx_app", "DROP ROLE dbx_app")
    command.upgrade(alembic_config(), "head")


@pytest.mark.usefixtures("app_role")
def test_upgrade_grants_dml_but_no_ddl() -> None:
    for table in ("users", "nodes"):
        assert _table_privileges(table) == dict.fromkeys(DML, True), table
    usage, create = _sql(
        "SELECT has_schema_privilege('dbx_app', 'public', 'USAGE')",
        "SELECT has_schema_privilege('dbx_app', 'public', 'CREATE')",
    )
    assert usage is True
    assert create is False
    (owns,) = _sql(
        "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner = 'dbx_app'"
    )
    assert owns == 0


@pytest.mark.usefixtures("app_role")
def test_default_privileges_cover_tables_created_later() -> None:
    _sql("CREATE TABLE grants_probe (id bigserial PRIMARY KEY)")
    assert _table_privileges("grants_probe") == dict.fromkeys(DML, True)
    (seq,) = _sql("SELECT has_sequence_privilege('dbx_app', 'grants_probe_id_seq', 'USAGE')")
    assert seq is True


@pytest.mark.usefixtures("app_role")
def test_downgrade_revokes_the_grants() -> None:
    command.downgrade(alembic_config(), "0002")
    # Schema USAGE is not checked: Postgres grants it to PUBLIC by default.
    assert _table_privileges("users") == dict.fromkeys(DML, False)
    (owns_defaults,) = _sql(
        "SELECT count(*) FROM pg_default_acl WHERE defaclacl::text LIKE '%dbx_app=%'"
    )
    assert owns_defaults == 0


def test_upgrade_is_a_no_op_without_the_app_role() -> None:
    (exists,) = _sql("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dbx_app')")
    if exists:
        pytest.skip("dbx_app exists in this database")
    config = alembic_config()
    command.downgrade(config, "0002")
    command.upgrade(config, "head")
