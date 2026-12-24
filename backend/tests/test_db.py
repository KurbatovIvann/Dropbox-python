"""Engine, session and the SQL readiness probe without a database (DRO-22)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.pool import NullPool

from dbx.core.config import Settings
from dbx.core.db import get_engine, get_session
from dbx.core.errors import UnavailableError
from dbx.repositories.probes import NotConfiguredProbe, ProbeResult, SqlProbe

URL = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"


def settings(url: str) -> Settings:
    return Settings(_env_file=None, database_url=url)


def test_engine_is_not_built_without_a_url() -> None:
    with pytest.raises(UnavailableError):
        get_engine(settings(""))


def test_engine_uses_asyncpg_without_a_pool() -> None:
    engine = get_engine(settings(URL))

    assert engine.url.drivername == "postgresql+asyncpg"
    # Serverless: no connections kept between invocations; Neon's pooler pools.
    assert isinstance(engine.pool, NullPool)


def test_engine_is_reused_for_the_same_url() -> None:
    assert get_engine(settings(URL)) is get_engine(settings(URL))
    assert get_engine(settings(URL)) is not get_engine(settings(URL.replace(":1/", ":2/")))


def test_neon_url_builds_an_engine_with_ssl_for_asyncpg() -> None:
    neon = "postgresql://u:p@ep-x-pooler.neon.tech/neondb?sslmode=require&channel_binding=require"

    engine = get_engine(settings(neon))

    assert engine.url.query == {"ssl": "require"}


async def test_session_dependency_yields_a_session_bound_to_the_engine() -> None:
    engine = get_engine(settings(URL))
    sessions = get_session(engine)

    session = await anext(sessions)

    assert isinstance(session, AsyncSession)
    assert session.bind is engine
    await sessions.aclose()


async def test_sql_probe_reports_refused_connection_by_type() -> None:
    result = await SqlProbe("postgres", get_engine(settings(URL)), timeout_s=2).check()

    assert result == ProbeResult("postgres", ok=False, reason="ConnectionRefusedError")


class _HangingEngine:
    @asynccontextmanager
    async def connect(self) -> AsyncIterator[None]:
        await asyncio.sleep(10)
        yield


async def test_sql_probe_times_out() -> None:
    engine: AsyncEngine = _HangingEngine()  # type: ignore[assignment]

    result = await SqlProbe("postgres", engine, timeout_s=0.01).check()

    assert result == ProbeResult("postgres", ok=False, reason="timeout")


async def test_not_configured_probe() -> None:
    assert await NotConfiguredProbe("postgres").check() == ProbeResult(
        "postgres", ok=False, reason="not configured"
    )


async def test_sql_probe_reports_unknown_url_option_as_failure() -> None:
    engine = get_engine(settings("postgresql+asyncpg://u:p@127.0.0.1:1/db?no_such_option=1"))

    result = await SqlProbe("postgres", engine, timeout_s=2).check()

    assert result == ProbeResult("postgres", ok=False, reason="TypeError")
