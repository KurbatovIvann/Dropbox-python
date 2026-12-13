"""Settings: which database URL wins and how it is normalised (DRO-19)."""

import pytest

from dbx.core.config import Settings, normalize_database_url

NEON_POOLED = (
    "postgresql://dbx_app:secret@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DBX_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_reads_database_url_from_vercel_neon_integration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", NEON_POOLED)

    settings = Settings(_env_file=None)

    assert settings.database_url == (
        "postgresql+asyncpg://dbx_app:secret@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"
        "?ssl=require"
    )


def test_dbx_database_url_wins_over_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", NEON_POOLED)
    monkeypatch.setenv("DBX_DATABASE_URL", "postgresql+asyncpg://dbx:dbx@localhost:5432/dbx")

    settings = Settings(_env_file=None)

    assert settings.database_url == "postgresql+asyncpg://dbx:dbx@localhost:5432/dbx"


def test_not_configured_when_neither_is_set() -> None:
    assert Settings(_env_file=None).database_url == ""


def test_field_name_still_works_in_code() -> None:
    settings = Settings(_env_file=None, database_url="postgres://u:p@h/db")

    assert settings.database_url == "postgresql+asyncpg://u:p@h/db"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""),
        ("postgres://u:p@h:5432/db", "postgresql+asyncpg://u:p@h:5432/db"),
        (
            "postgresql://u:p@h/db?sslmode=verify-full",
            "postgresql+asyncpg://u:p@h/db?ssl=verify-full",
        ),
        ("postgresql+asyncpg://u:p@h/db?ssl=require", "postgresql+asyncpg://u:p@h/db?ssl=require"),
        (
            "postgresql://u:p@h/db?channel_binding=require&application_name=dbx",
            "postgresql+asyncpg://u:p@h/db?application_name=dbx",
        ),
        # Percent-encoded passwords survive untouched.
        ("postgresql://u:p%40ss@h/db", "postgresql+asyncpg://u:p%40ss@h/db"),
    ],
)
def test_normalize_database_url(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected
