"""Acceptance tests for DRO-22: /readyz checks Postgres with `SELECT 1` through the engine.

Written by QA from the "Done when" criteria of DRO-22, not from the implementation:

1. Given a reachable Postgres, When /readyz runs, Then its Postgres check is ok (a real query
   through the app's engine, not only an open TCP port).
2. Given Postgres refuses the connection (wrong credentials, missing database, TLS required by
   the client but not offered by the server), Then the Postgres check fails with a reason that
   names the failure type only and the response leaks no user name, password, host or database.
3. Given a Neon-style URL with `sslmode=require`, Then the client really requires TLS: it does
   not silently fall back to plain text. (The positive case needs a TLS server, i.e. Neon; the
   Implementer defers it to the first preview, DRO-24.)

Storage is not configured here (MinIO is not part of this suite), so /readyz is 503 overall and
only the `postgres` entry is asserted.
"""

import os
import re
from urllib.parse import urlsplit, urlunsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_engine

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1", reason="needs DBX_INTEGRATION=1 with Postgres"
)

# Distinctive values, so a leak in the response body is unambiguous.
LEAKY_USER = "qa_leak_probe_user"
LEAKY_PASSWORD = "qa_leak_probe_password"  # noqa: S105 - a fake, for the leak check
LEAKY_DATABASE = "qa_leak_missing_db"


def real_url() -> str:
    url = os.environ.get("DBX_DATABASE_URL", "")
    if not url:
        pytest.skip("needs DBX_DATABASE_URL pointing at the integration Postgres")
    return url


def with_parts(
    url: str,
    *,
    user: str | None = None,
    password: str | None = None,
    database: str | None = None,
    query: str | None = None,
) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    netloc = f"{user or parts.username}:{password or parts.password}@{host}{port}"
    path = f"/{database}" if database else parts.path
    return urlunsplit((parts.scheme, netloc, path, parts.query if query is None else query, ""))


def use_database(app: FastAPI, url: str) -> None:
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, database_url=url, storage_endpoint_url="", readiness_timeout_s=5
    )


async def postgres_check(client: AsyncClient) -> tuple[dict[str, object], str]:
    response = await client.get("/api/v1/readyz")
    assert response.status_code in (200, 503), response.text
    checks = {c["name"]: c for c in response.json()["checks"]}
    return dict(checks["postgres"]), response.text


# ---------------------------------------------------------------- criterion 1


async def test_readyz_postgres_check_is_ok_against_real_postgres(
    app: FastAPI, client: AsyncClient
) -> None:
    use_database(app, real_url())

    check, _ = await postgres_check(client)

    assert check == {"name": "postgres", "ok": True, "reason": None}


async def test_readyz_postgres_check_is_ok_with_a_libpq_style_url(
    app: FastAPI, client: AsyncClient
) -> None:
    # The URL as Neon/Vercel hand it over (`postgresql://`), normalised by the app for asyncpg.
    url = real_url().replace("postgresql+asyncpg://", "postgresql://", 1)
    use_database(app, url)

    check, _ = await postgres_check(client)

    assert check["ok"] is True


# ---------------------------------------------------------------- criterion 2


def assert_reason_is_a_type_name(check: dict[str, object]) -> None:
    assert check["ok"] is False
    reason = check["reason"]
    assert isinstance(reason, str)
    # A bare exception type name: no message, so nothing from the DSN or the server.
    assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", reason), reason
    assert reason not in ("not configured", "timeout")


def assert_no_leak(body: str, url: str) -> None:
    parts = urlsplit(url)
    for secret in (LEAKY_USER, LEAKY_PASSWORD, LEAKY_DATABASE, parts.password, parts.hostname):
        assert secret
        assert secret not in body, f"readiness response leaks {secret!r}"


async def test_readyz_wrong_password_reports_type_without_credentials(
    app: FastAPI, client: AsyncClient
) -> None:
    url = with_parts(real_url(), user=LEAKY_USER, password=LEAKY_PASSWORD)
    use_database(app, url)

    check, body = await postgres_check(client)

    assert_reason_is_a_type_name(check)
    assert_no_leak(body, url)


async def test_readyz_missing_database_reports_type_without_its_name(
    app: FastAPI, client: AsyncClient
) -> None:
    url = with_parts(real_url(), database=LEAKY_DATABASE)
    use_database(app, url)

    check, body = await postgres_check(client)

    assert_reason_is_a_type_name(check)
    for secret in (LEAKY_DATABASE, urlsplit(url).password, urlsplit(url).hostname):
        assert secret and secret not in body, f"readiness response leaks {secret!r}"


# ---------------------------------------------------------------- criterion 3


async def test_sslmode_require_is_enforced_not_silently_dropped(
    app: FastAPI, client: AsyncClient
) -> None:
    # The local Postgres has no TLS. A client that honours `sslmode=require` must refuse it;
    # a client that ignored the parameter would connect in plain text and report ok. Real
    # credentials, so TLS is the only thing that can make this check fail.
    url = with_parts(real_url(), query="sslmode=require&channel_binding=require").replace(
        "postgresql+asyncpg://", "postgresql://", 1
    )
    if not await _server_has_tls_off():
        pytest.skip("the integration Postgres offers TLS; the negative case needs plain text")
    use_database(app, url)

    check, body = await postgres_check(client)

    assert_reason_is_a_type_name(check)
    for secret in (urlsplit(url).password, urlsplit(url).hostname):
        assert secret and secret not in body, f"readiness response leaks {secret!r}"


async def _server_has_tls_off() -> bool:
    """True when the integration Postgres has TLS turned off (`SHOW ssl` = off)."""
    engine = get_engine(Settings(_env_file=None, database_url=real_url()))
    async with engine.connect() as conn:
        return bool(await conn.scalar(text("SHOW ssl")) == "off")
