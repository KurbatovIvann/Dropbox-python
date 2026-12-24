"""Settings: which database URL wins and how it is normalised (DRO-19)."""

from pathlib import Path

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
    monkeypatch.delenv("DBX_NEON_DATABASE_URL", raising=False)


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


def test_dbx_database_url_from_env_file_wins_over_process_database_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A developer with DATABASE_URL exported (another project, `vercel env pull`) must still
    # get the local database from .env.
    env_file = tmp_path / ".env"
    env_file.write_text("DBX_DATABASE_URL=postgresql+asyncpg://dbx:dbx@localhost:5432/dbx\n")
    monkeypatch.setenv("DATABASE_URL", NEON_POOLED)

    settings = Settings(_env_file=env_file)

    assert settings.database_url == "postgresql+asyncpg://dbx:dbx@localhost:5432/dbx"


def test_database_url_from_env_file_is_used_when_dbx_is_unset(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"DATABASE_URL={NEON_POOLED}\n")

    assert Settings(_env_file=env_file).database_url.startswith("postgresql+asyncpg://dbx_app:")


def test_empty_dbx_database_url_falls_back_to_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DBX_DATABASE_URL", "")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")

    assert Settings(_env_file=None).database_url == "postgresql+asyncpg://u:p@h/db"


def test_fallback_url_is_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", NEON_POOLED)

    assert "neon_database_url" not in repr(Settings(_env_file=None))


@pytest.mark.parametrize("env_name", ["DBX_DATABASE_URL", "DATABASE_URL"])
def test_database_password_is_not_in_repr(monkeypatch: pytest.MonkeyPatch, env_name: str) -> None:
    password = "pw-Zq7xK2"  # noqa: S105 - fake credential for the test only
    monkeypatch.setenv(env_name, f"postgresql://dbx_app:{password}@h/neondb?sslmode=require")

    settings = Settings(_env_file=None)

    assert password in settings.database_url
    assert password not in repr(settings)
    assert password not in str(settings)


def test_dbx_neon_database_url_is_the_documented_populate_by_name_side_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Documented in Settings: populate_by_name also reads `DBX_<field>` for aliased fields.
    monkeypatch.setenv("DBX_NEON_DATABASE_URL", "postgresql://u:p@h/db")

    assert Settings(_env_file=None).database_url == "postgresql+asyncpg://u:p@h/db"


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
        # Unix sockets: empty host, the socket in the query. Kept byte for byte.
        (
            "postgresql+asyncpg:///db?host=/var/run/postgresql",
            "postgresql+asyncpg:///db?host=/var/run/postgresql",
        ),
        ("postgresql:///db?host=/tmp", "postgresql+asyncpg:///db?host=/tmp"),
        # An explicit ssl wins over sslmode; no duplicate key.
        (
            "postgresql://u@h/db?ssl=verify-full&sslmode=require",
            "postgresql+asyncpg://u@h/db?ssl=verify-full",
        ),
        # asyncpg accepts target_session_attrs: keep it.
        (
            "postgresql://u@h/db?target_session_attrs=read-write",
            "postgresql+asyncpg://u@h/db?target_session_attrs=read-write",
        ),
        # Only libpq-only options: the query disappears.
        ("postgresql://u@h/db?channel_binding=require", "postgresql+asyncpg://u@h/db"),
        ("mysql://u@h/db", "mysql://u@h/db"),
        # Other drivers keep their libpq options: only asyncpg needs the rewrite.
        (
            "postgresql+psycopg://u@h/db?sslmode=require&channel_binding=require",
            "postgresql+psycopg://u@h/db?sslmode=require&channel_binding=require",
        ),
        ("mysql://u@h/db?sslmode=REQUIRED", "mysql://u@h/db?sslmode=REQUIRED"),
        # A fragment is kept verbatim, also when the query is rewritten.
        (
            "postgresql://u@h/db?sslmode=require#a%20b?sslmode=x",
            "postgresql+asyncpg://u@h/db?ssl=require#a%20b?sslmode=x",
        ),
        ("postgresql://u@h/db#frag", "postgresql+asyncpg://u@h/db#frag"),
        ("postgresql://u@h/db?ssl=require#frag", "postgresql+asyncpg://u@h/db?ssl=require#frag"),
        ("postgresql://u@h/db?channel_binding=require#f", "postgresql+asyncpg://u@h/db#f"),
    ],
)
def test_normalize_database_url(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected
