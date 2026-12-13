"""Acceptance tests for DRO-19: /readyz uses the DATABASE_URL that Vercel and Neon provide.

Written by QA from the "Done when" criteria of DRO-19, not from the implementation:

1. Given only `DATABASE_URL` is set, When /readyz runs, Then the Postgres check connects to
   that database.
2. Given `DBX_DATABASE_URL` is set, Then it wins over `DATABASE_URL`.
3. The DSN scheme the integration provides works with the chosen async driver (asyncpg).

No real Postgres is needed. Since DRO-22 the Postgres check runs `SELECT 1` through the
SQLAlchemy engine, so "which database does readiness talk to" is read from the engine the
health service builds (`engine_urls`), and port 1 on loopback stands in for "a database that
is not there" (asyncpg gets ConnectionRefusedError). Real round-trips live in
backend/tests/integration.
"""

from urllib.parse import parse_qsl, urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine

from dbx.core import db
from dbx.core.config import Settings, get_settings
from dbx.repositories.probes import ProbeResult
from dbx.services import health

# Port 1 on loopback is never served.
UNREACHABLE = "127.0.0.1:1"
NEON_QUERY = "?sslmode=require&channel_binding=require"


def neon_url(hostport: str) -> str:
    """A URL shaped like the pooled one the Neon-Managed Vercel integration sets."""
    return f"postgresql://neondb_owner:npg_secret@{hostport}/neondb{NEON_QUERY}"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # CI sets DBX_* for the integration suite; each test sets exactly what it needs.
    for name in ("DBX_DATABASE_URL", "DATABASE_URL", "DBX_STORAGE_ENDPOINT_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def settings_from_env(app: FastAPI) -> None:
    """Build settings from the process environment only (no .env file), per request."""
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, storage_endpoint_url="", readiness_timeout_s=1
    )


@pytest.fixture
def engine_urls(monkeypatch: pytest.MonkeyPatch) -> list[URL]:
    """Records the URL of every engine the health service asks for."""
    urls: list[URL] = []

    def _recording_get_engine(settings: Settings) -> AsyncEngine:
        engine = db.get_engine(settings)
        urls.append(engine.url)
        return engine

    monkeypatch.setattr(health, "get_engine", _recording_get_engine)
    return urls


class _NoNetworkProbe:
    def __init__(self, name: str, engine: AsyncEngine, timeout_s: float) -> None:
        self.name = name

    async def check(self) -> ProbeResult:
        return ProbeResult(self.name, ok=False, reason="ConnectionRefusedError")


async def postgres_check(client: AsyncClient) -> dict[str, object]:
    response = await client.get("/api/v1/readyz")
    # Storage is not configured in these tests, so readiness is always 503 overall.
    assert response.status_code == 503
    checks = {c["name"]: c for c in response.json()["checks"]}
    return dict(checks["postgres"])


# ---------------------------------------------------------------- criterion 1


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_postgres_connects_when_only_database_url_is_set(
    client: AsyncClient, engine_urls: list[URL], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", neon_url(UNREACHABLE))

    await postgres_check(client)

    assert [(u.drivername, u.host, u.port, u.database) for u in engine_urls] == [
        ("postgresql+asyncpg", "127.0.0.1", 1, "neondb")
    ]


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_postgres_is_configured_but_unreachable_from_database_url(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", neon_url(UNREACHABLE))

    check = await postgres_check(client)

    assert check["ok"] is False
    assert check["reason"] != "not configured"
    assert check["reason"] == "ConnectionRefusedError"


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_postgres_targets_neon_host_on_default_port(
    client: AsyncClient, engine_urls: list[URL], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Neon URLs carry no port: the engine keeps none, so asyncpg dials its default 5432.
    host = "ep-cool-name-a1b2c3-pooler.eu-central-1.aws.neon.tech"
    monkeypatch.setenv("DATABASE_URL", neon_url(host))
    # Stop before any network (no DNS for the fake host): only the target is under test.
    monkeypatch.setattr(health, "SqlProbe", _NoNetworkProbe)

    await postgres_check(client)

    assert [(u.host, u.port) for u in engine_urls] == [(host, None)]


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_postgres_not_configured_when_no_database_url_is_set(
    client: AsyncClient,
) -> None:
    check = await postgres_check(client)

    assert check == {"name": "postgres", "ok": False, "reason": "not configured"}


# ---------------------------------------------------------------- criterion 2


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_uses_dbx_database_url_over_database_url(
    client: AsyncClient, engine_urls: list[URL], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx")
    monkeypatch.setenv("DATABASE_URL", neon_url("ep-x-pooler.neon.tech"))

    await postgres_check(client)

    assert [(u.host, u.database) for u in engine_urls] == [("127.0.0.1", "dbx")]


@pytest.mark.usefixtures("settings_from_env")
async def test_readyz_ignores_reachable_database_url_when_dbx_database_url_is_set(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", f"postgresql+asyncpg://dbx:dbx@{UNREACHABLE}/dbx")
    monkeypatch.setenv("DATABASE_URL", neon_url("ep-x-pooler.neon.tech"))

    check = await postgres_check(client)

    assert check["ok"] is False
    assert check["reason"] == "ConnectionRefusedError"


def test_dbx_database_url_value_is_kept_as_is_when_both_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = "postgresql+asyncpg://dbx:dbx@localhost:5432/dbx"
    monkeypatch.setenv("DBX_DATABASE_URL", local)
    monkeypatch.setenv("DATABASE_URL", neon_url("ep-x-pooler.neon.tech"))

    assert Settings(_env_file=None).database_url == local


# ---------------------------------------------------------------- criterion 3

# Query keys the Neon URLs below may keep: SQLAlchemy's asyncpg dialect passes query keys
# through as asyncpg.connect() kwargs, and of libpq's options only `ssl` (from `sslmode`)
# is one. `channel_binding` and `sslmode` themselves must be gone.
ASYNCPG_SAFE_QUERY_KEYS = {"ssl"}


@pytest.mark.parametrize(
    "raw",
    [
        neon_url("ep-x-pooler.eu-central-1.aws.neon.tech"),
        "postgres://u:p@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require",
        "postgresql://u:p@ep-x.eu-central-1.aws.neon.tech:5432/neondb",
    ],
)
def test_integration_dsn_is_usable_by_asyncpg(raw: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", raw)

    url = urlsplit(Settings(_env_file=None).database_url)

    assert url.scheme == "postgresql+asyncpg"
    query = dict(parse_qsl(url.query))
    assert set(query) <= ASYNCPG_SAFE_QUERY_KEYS
    assert urlsplit(raw).hostname == url.hostname
    assert urlsplit(raw).path == url.path
    assert (urlsplit(raw).username, urlsplit(raw).password) == (url.username, url.password)


def test_neon_ssl_requirement_is_kept_for_asyncpg(monkeypatch: pytest.MonkeyPatch) -> None:
    # Neon rejects non-TLS connections: dropping sslmode instead of translating it would break.
    monkeypatch.setenv("DATABASE_URL", neon_url("ep-x-pooler.neon.tech"))

    query = dict(parse_qsl(urlsplit(Settings(_env_file=None).database_url).query))

    assert query.get("ssl") == "require"
