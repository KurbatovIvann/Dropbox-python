"""Acceptance tests for DRO-31, written by QA from the issue's "Done when" (ADR-010).

1. `populate_by_name` is dropped from `Settings`, or the third name it creates
   (`DBX_NEON_DATABASE_URL`) is documented.
2. `database_url` credentials do not appear in `repr(Settings())`.
3. The `sslmode` -> `ssl` rewrite runs only for asyncpg URLs, and a `#fragment` is kept verbatim.
"""

from pathlib import Path

import pytest

from dbx.core import config
from dbx.core.config import Settings, normalize_database_url

PASSWORD = "Pw-acceptance-9Hq"  # noqa: S105 - fake credential for the test only
ENV_NAMES = ("DBX_DATABASE_URL", "DATABASE_URL", "DBX_NEON_DATABASE_URL")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# --- 1. populate_by_name dropped or documented ------------------------------------------------


def test_populate_by_name_is_dropped_or_its_third_name_is_documented() -> None:
    if not Settings.model_config.get("populate_by_name", False):
        return
    source = Path(config.__file__).read_text(encoding="utf-8")
    assert "DBX_NEON_DATABASE_URL" in source, (
        "populate_by_name is kept, so DBX_NEON_DATABASE_URL must be documented in Settings"
    )


# --- 2. credentials stay out of repr(Settings()) ---------------------------------------------


@pytest.mark.parametrize("env_name", ["DBX_DATABASE_URL", "DATABASE_URL"])
@pytest.mark.parametrize(
    "url",
    [
        f"postgresql://dbx_app:{PASSWORD}@ep-x-pooler.neon.tech/neondb?sslmode=require",
        f"postgres://dbx_app:{PASSWORD}@ep-x.neon.tech/neondb",
        f"postgresql+asyncpg://dbx_app:{PASSWORD}@localhost:5432/dbx",
    ],
)
def test_database_password_is_absent_from_repr(
    monkeypatch: pytest.MonkeyPatch, env_name: str, url: str
) -> None:
    monkeypatch.setenv(env_name, url)

    settings = Settings(_env_file=None)

    assert PASSWORD in settings.database_url  # the setting itself is still usable
    assert PASSWORD not in repr(settings)
    assert PASSWORD not in str(settings)


def test_database_password_is_absent_from_repr_when_set_in_code() -> None:
    settings = Settings(_env_file=None, database_url=f"postgresql://u:{PASSWORD}@h/db")

    assert PASSWORD in settings.database_url
    assert PASSWORD not in repr(settings)


# --- 3. sslmode -> ssl only for asyncpg URLs; #fragment kept verbatim ------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # libpq schemes become asyncpg, so they get the rewrite.
        ("postgres://u@h/db?sslmode=require", "postgresql+asyncpg://u@h/db?ssl=require"),
        ("postgresql://u@h/db?sslmode=require", "postgresql+asyncpg://u@h/db?ssl=require"),
        # An URL that already names asyncpg gets it too.
        (
            "postgresql+asyncpg://u@h/db?sslmode=require",
            "postgresql+asyncpg://u@h/db?ssl=require",
        ),
    ],
)
def test_sslmode_is_rewritten_for_asyncpg_urls(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "postgresql+psycopg://u@h/db?sslmode=require",
        "postgresql+psycopg2://u@h/db?sslmode=verify-full&channel_binding=require",
        "postgresql+pg8000://u@h/db?sslmode=require&gssencmode=disable",
        "mysql://u@h/db?sslmode=REQUIRED",
        "mysql+aiomysql://u@h/db?ssl_mode=REQUIRED&sslmode=x",
        "sqlite:///tmp/x.db?sslmode=require",
        "postgresql+psycopg://u@h/db?sslmode=require#frag",
    ],
)
def test_non_asyncpg_urls_are_left_byte_for_byte(raw: str) -> None:
    assert normalize_database_url(raw) == raw


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # No query at all.
        ("postgresql://u@h/db#frag", "postgresql+asyncpg://u@h/db#frag"),
        # Query that needs no rewrite.
        ("postgresql://u@h/db?ssl=require#frag", "postgresql+asyncpg://u@h/db?ssl=require#frag"),
        # Query that is rewritten: the fragment is still untouched.
        (
            "postgresql://u@h/db?sslmode=require#frag",
            "postgresql+asyncpg://u@h/db?ssl=require#frag",
        ),
        # Query that disappears (only libpq-only options).
        ("postgresql://u@h/db?channel_binding=require#frag", "postgresql+asyncpg://u@h/db#frag"),
        # Fragment that looks like a query or holds encoded bytes is not parsed or re-encoded.
        (
            "postgresql://u@h/db?sslmode=require#x?sslmode=disable&channel_binding=require",
            "postgresql+asyncpg://u@h/db?ssl=require#x?sslmode=disable&channel_binding=require",
        ),
        ("postgresql://u@h/db#a%20b/c?d=e", "postgresql+asyncpg://u@h/db#a%20b/c?d=e"),
        # An empty fragment is kept too.
        ("postgresql://u@h/db?sslmode=require#", "postgresql+asyncpg://u@h/db?ssl=require#"),
        # Already-asyncpg URL with a fragment.
        (
            "postgresql+asyncpg://u@h/db?sslmode=require#frag",
            "postgresql+asyncpg://u@h/db?ssl=require#frag",
        ),
    ],
)
def test_fragment_is_kept_verbatim(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


def test_fragment_is_kept_through_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db?sslmode=require#a%20b")

    assert (
        Settings(_env_file=None).database_url == "postgresql+asyncpg://u:p@h/db?ssl=require#a%20b"
    )


def test_non_asyncpg_url_is_kept_through_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "postgresql+psycopg://u:p@h/db?sslmode=require&channel_binding=require"
    monkeypatch.setenv("DBX_DATABASE_URL", url)

    assert Settings(_env_file=None).database_url == url
