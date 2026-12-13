"""Unit tests for scripts/deploy/preview-migrate.sh (DRO-24).

The script runs in the Vercel build with a fake `make` first on PATH, so nothing touches a
database: the fake records its arguments and the environment it was given.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "deploy" / "preview-migrate.sh"
BASH = shutil.which("bash") or "/bin/bash"
DIRECT = "postgresql://dbx_app:s3cret@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require"
POOLED = "postgresql://dbx_app:s3cret@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"
FAKE_MAKE = """#!/bin/sh
printf '%s\\n' "$*" > "$RECORD_DIR/args"
env > "$RECORD_DIR/env"
exit "${FAKE_MAKE_EXIT:-0}"
"""


def run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "make"
    fake.write_text(FAKE_MAKE)
    fake.chmod(0o755)
    base = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RECORD_DIR": str(tmp_path)}
    return subprocess.run(  # noqa: S603 - fixed argv, test-only environment
        [BASH, str(SCRIPT)],
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def make_env(tmp_path: Path) -> dict[str, str]:
    lines = (tmp_path / "env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


@pytest.mark.parametrize("vercel_env", [None, "production", "development", "Preview", ""])
def test_non_preview_builds_never_migrate(tmp_path: Path, vercel_env: str | None) -> None:
    env = {"DATABASE_URL_UNPOOLED": DIRECT}
    if vercel_env is not None:
        env["VERCEL_ENV"] = vercel_env
    result = run(tmp_path, **env)
    assert result.returncode == 0, result.stderr
    assert "skipped" in result.stdout
    assert not (tmp_path / "args").exists()


def test_preview_runs_be_migrate_with_the_direct_url(tmp_path: Path) -> None:
    result = run(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=DIRECT, DATABASE_URL=POOLED)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "args").read_text().strip() == "be-migrate"
    env = make_env(tmp_path)
    assert env["DBX_MIGRATIONS_DATABASE_URL"] == DIRECT
    assert env["UV_LOCKED"] == "1"
    assert env["UV_NO_DEV"] == "1"
    assert not env["UV_PROJECT_ENVIRONMENT"].startswith(str(ROOT))


def test_preview_overrides_a_preset_migrations_url(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        VERCEL_ENV="preview",
        DATABASE_URL_UNPOOLED=DIRECT,
        DBX_MIGRATIONS_DATABASE_URL="postgresql://other@elsewhere/db",
    )
    assert result.returncode == 0, result.stderr
    assert make_env(tmp_path)["DBX_MIGRATIONS_DATABASE_URL"] == DIRECT


@pytest.mark.parametrize("unpooled", [None, ""])
def test_preview_without_unpooled_url_fails(tmp_path: Path, unpooled: str | None) -> None:
    env = {"VERCEL_ENV": "preview", "DATABASE_URL": POOLED}
    if unpooled is not None:
        env["DATABASE_URL_UNPOOLED"] = unpooled
    result = run(tmp_path, **env)
    assert result.returncode == 1
    assert "DATABASE_URL_UNPOOLED is not set" in result.stderr
    assert not (tmp_path / "args").exists()


def test_preview_refuses_a_pooled_url(tmp_path: Path) -> None:
    result = run(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=POOLED)
    assert result.returncode == 1
    assert "pooler" in result.stderr
    assert not (tmp_path / "args").exists()


def test_failed_migration_fails_the_build(tmp_path: Path) -> None:
    result = run(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=DIRECT, FAKE_MAKE_EXIT="2")
    assert result.returncode == 2


@pytest.mark.parametrize("url", [DIRECT, POOLED])
def test_urls_are_never_printed(tmp_path: Path, url: str) -> None:
    result = run(tmp_path, VERCEL_ENV="preview", DATABASE_URL_UNPOOLED=url)
    assert "s3cret" not in result.stdout + result.stderr


def test_vercel_build_migrates_first() -> None:
    build = json.loads((ROOT / "vercel.json").read_text())["buildCommand"]
    assert build.startswith("bash scripts/deploy/preview-migrate.sh && ")


def test_be_migrate_runs_alembic_upgrade_head() -> None:
    makefile = (ROOT / "Makefile").read_text()
    assert "\nbe-migrate: ## " in makefile
    recipe = makefile.split("\nbe-migrate: ", 1)[1].splitlines()[1]
    assert recipe == "\t$(UV) run alembic upgrade head"
