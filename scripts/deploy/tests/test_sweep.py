"""Unit tests for scripts/deploy/sweep.sh and .github/workflows/sweep-uploads.yml (DRO-41).

The script runs with a fake `uv` first on PATH: it records its arguments and the environment the
job would see in calls.jsonl, prints FAKE_OUTPUT and exits with FAKE_EXIT, so nothing reaches a
database or R2.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "deploy" / "sweep.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "sweep-uploads.yml"
BASH = shutil.which("bash") or "/bin/bash"
PASSWORD = "s3cr%2Ft"  # noqa: S105 - fake, URL-encoded "s3cr/t"
POOLED_HOST = "ep-prod-1-pooler.eu-central-1.aws.neon.tech"
DB_URL = f"postgresql://dbx_app:{PASSWORD}@{POOLED_HOST}/neondb?sslmode=require"
R2_KEY = "fake-r2-access-key"
R2_SECRET = "fake-r2-secret-value"  # noqa: S105 - fake value
SECRETS = (PASSWORD, "s3cr/t", R2_SECRET)
DONE = "INFO dbx.jobs.sweep_uploads sweep done: scanned=3 counted=1 released=2 skipped=0 failed=0"
FAILED = "INFO dbx.jobs.sweep_uploads sweep done: scanned=2 counted=0 released=1 skipped=0 failed=1"
JOB_ENV = (
    "DBX_DATABASE_URL",
    "DATABASE_URL",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "DBX_STORAGE_ACCESS_KEY_ID",
    "DBX_STORAGE_SECRET_ACCESS_KEY",
)

FAKE_UV = f"""#!{sys.executable}
import json, os, sys
entry = {{"args": sys.argv[1:], "env": {{k: os.environ.get(k) for k in {JOB_ENV!r}}}}}
with open(os.environ["RECORD"], "a") as f:
    f.write(json.dumps(entry) + "\\n")
sys.stderr.write(os.environ.get("FAKE_OUTPUT", ""))
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""

TRACEBACK = f"""Traceback (most recent call last):
  File "/repo/backend/dbx/jobs/sweep_uploads.py", line 49, in main
    report = asyncio.run(sweep(load_settings()))
sqlalchemy.exc.ProgrammingError: column nodes.released_at does not exist
[SQL: SELECT ... WHERE nodes.storage_key = $1]
[parameters: ('users/7f3a/files/9b1c', '{PASSWORD}')]
"""


def run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "uv").write_text(FAKE_UV)
    (bin_dir / "uv").chmod(0o755)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RECORD": str(tmp_path / "calls.jsonl"),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "DBX_DATABASE_URL": DB_URL,
        "DBX_STORAGE_ENDPOINT_URL": "https://acct.r2.cloudflarestorage.com",
        "DBX_STORAGE_BUCKET": "dbx-prod",
        "DBX_STORAGE_ACCESS_KEY_ID": R2_KEY,
        "DBX_STORAGE_SECRET_ACCESS_KEY": R2_SECRET,
        "FAKE_OUTPUT": DONE + "\n",
    }
    base.update(env)
    return subprocess.run(  # noqa: S603 - fixed script, test-controlled env
        [BASH, str(SCRIPT)],
        env=base,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    record = tmp_path / "calls.jsonl"
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]


def summary(tmp_path: Path) -> str:
    path = tmp_path / "summary.md"
    return path.read_text() if path.exists() else ""


def assert_no_secret(tmp_path: Path, result: subprocess.CompletedProcess[str]) -> None:
    for line in (result.stdout + result.stderr + summary(tmp_path)).splitlines():
        if line.startswith("::add-mask::"):
            continue
        for secret in SECRETS:
            assert secret not in line, line


# ---------------------------------------------------------------- script


def test_runs_the_job_once_with_runtime_dependencies_only(tmp_path: Path) -> None:
    result = run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    (call,) = calls(tmp_path)
    assert call["args"] == [
        "run",
        "--frozen",
        "--no-dev",
        "python",
        "-m",
        "dbx.jobs.sweep_uploads",
    ]
    assert call["env"]["DBX_DATABASE_URL"] == DB_URL
    assert call["env"]["DBX_STORAGE_SECRET_ACCESS_KEY"] == R2_SECRET


def test_success_puts_the_counts_in_a_notice_and_the_summary(tmp_path: Path) -> None:
    result = run(tmp_path)
    counts = "sweep done: scanned=3 counted=1 released=2 skipped=0 failed=0"
    assert f"::notice title=sweep::{counts}" in result.stdout
    assert counts in summary(tmp_path)
    assert_no_secret(tmp_path, result)


def test_masks_the_url_both_password_forms_and_the_r2_secret_first(tmp_path: Path) -> None:
    result = run(tmp_path)
    masks = {line for line in result.stdout.splitlines() if line.startswith("::add-mask::")}
    assert {
        f"::add-mask::{DB_URL}",
        f"::add-mask::{PASSWORD}",
        "::add-mask::s3cr/t",
        f"::add-mask::{R2_SECRET}",
    } <= masks
    assert result.stdout.startswith("::add-mask::")


def test_fallback_names_never_reach_the_job(tmp_path: Path) -> None:
    run(
        tmp_path,
        DATABASE_URL="postgresql://dbx_migrator:x@direct.neon.tech/neondb",
        R2_ACCESS_KEY_ID="other-key",
        R2_SECRET_ACCESS_KEY="other-secret",  # noqa: S106 - fake value
    )
    (call,) = calls(tmp_path)
    assert call["env"]["DATABASE_URL"] is None
    assert call["env"]["R2_ACCESS_KEY_ID"] is None
    assert call["env"]["R2_SECRET_ACCESS_KEY"] is None


def test_some_failed_uploads_fail_the_run_with_the_counts(tmp_path: Path) -> None:
    result = run(tmp_path, FAKE_EXIT="1", FAKE_OUTPUT=FAILED + "\n")
    assert result.returncode == 1
    assert "::error title=sweep::sweep done: scanned=2" in result.stderr
    assert "retried next run" in summary(tmp_path)


def test_a_config_error_fails_the_run_with_the_field_names(tmp_path: Path) -> None:
    output = "ERROR dbx.jobs.sweep_uploads sweep not run: invalid settings: sweep_batch_size\n"
    result = run(tmp_path, FAKE_EXIT="2", FAKE_OUTPUT=output)
    assert result.returncode == 2
    message = "sweep not run: invalid settings: sweep_batch_size: configuration error"
    assert f"::error title=sweep::{message}" in result.stderr
    assert message in summary(tmp_path)


def test_a_crash_shows_frames_and_type_but_never_the_message(tmp_path: Path) -> None:
    result = run(tmp_path, FAKE_EXIT="1", FAKE_OUTPUT=TRACEBACK)
    assert result.returncode == 1
    assert "crashed with sqlalchemy.exc.ProgrammingError" in result.stderr
    assert 'File "/repo/backend/dbx/jobs/sweep_uploads.py", line 49' in result.stdout
    everything = result.stdout + result.stderr + summary(tmp_path)
    assert "released_at" not in everything
    assert "users/7f3a" not in everything
    assert_no_secret(tmp_path, result)


def test_an_unknown_exit_code_is_kept_and_reported(tmp_path: Path) -> None:
    result = run(tmp_path, FAKE_EXIT="137", FAKE_OUTPUT="")
    assert result.returncode == 137
    assert "exited with code 137: unknown error" in result.stderr


def test_the_log_is_deleted(tmp_path: Path) -> None:
    run(tmp_path, FAKE_EXIT="1", FAKE_OUTPUT=TRACEBACK)
    assert not (tmp_path / "sweep.log").exists()


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"DBX_DATABASE_URL": ""}, "DBX_DATABASE_URL is not set"),
        (
            {"DBX_DATABASE_URL": f"postgresql://dbx_migrator:{PASSWORD}@{POOLED_HOST}/neondb"},
            "uses dbx_migrator",
        ),
        (
            {"DBX_DATABASE_URL": f"postgresql://neondb_owner:{PASSWORD}@{POOLED_HOST}/neondb"},
            "uses neondb_owner",
        ),
        ({"DBX_DATABASE_URL": f"postgresql://{POOLED_HOST}/neondb"}, "names no role"),
        ({"DBX_STORAGE_SECRET_ACCESS_KEY": ""}, "the R2 key is not set"),
        ({"DBX_STORAGE_ACCESS_KEY_ID": ""}, "the R2 key is not set"),
        ({"DBX_STORAGE_BUCKET": ""}, "DBX_STORAGE_BUCKET"),
    ],
)
def test_refuses_missing_or_over_privileged_credentials(
    tmp_path: Path, env: dict[str, str], expected: str
) -> None:
    result = run(tmp_path, **env)
    assert result.returncode == 2
    assert expected in result.stderr
    assert expected in summary(tmp_path)
    assert calls(tmp_path) == []
    assert_no_secret(tmp_path, result)


# ---------------------------------------------------------------- workflow


def workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def test_workflow_runs_hourly_and_on_demand_one_at_a_time() -> None:
    wf = workflow()
    on = wf.get("on", wf.get(True))  # PyYAML reads the bare key `on` as True
    assert isinstance(on, dict)
    assert on["schedule"] == [{"cron": "17 * * * *"}]
    assert "workflow_dispatch" in on
    assert set(on) == {"schedule", "workflow_dispatch"}
    assert wf["concurrency"] == {"group": "sweep-uploads", "cancel-in-progress": False}
    assert wf["permissions"] == {"contents": "read"}


def test_workflow_runs_in_production_from_main_and_honours_the_kill_switch() -> None:
    job = workflow()["jobs"]["sweep"]
    assert job["environment"] == "production"
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "vars.AGENTS_PAUSED != 'true'" in job["if"]
    assert job["timeout-minutes"] <= 30


def test_workflow_pins_actions_and_keeps_no_git_credentials() -> None:
    steps = workflow()["jobs"]["sweep"]["steps"]
    for step in steps:
        if "uses" in step:
            ref = step["uses"].split("@", 1)[1]
            assert len(ref) == 40, step["uses"]
            assert all(c in "0123456789abcdef" for c in ref), step["uses"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def test_workflow_installs_from_the_lockfile_and_calls_the_script() -> None:
    steps = workflow()["jobs"]["sweep"]["steps"]
    runs = [s["run"] for s in steps if "run" in s]
    assert "uv sync --frozen --no-dev" in runs
    assert runs[-1] == "scripts/deploy/sweep.sh"
    assert os.access(SCRIPT, os.X_OK)


def test_workflow_scopes_secrets_to_the_sweep_step() -> None:
    wf = workflow()
    assert "secrets." not in json.dumps(wf["env"])
    steps = wf["jobs"]["sweep"]["steps"]
    with_secrets = [s for s in steps if "secrets." in json.dumps(s)]
    assert [s["run"] for s in with_secrets] == ["scripts/deploy/sweep.sh"]
    assert with_secrets[0]["env"] == {
        "DBX_DATABASE_URL": "${{ secrets.DBX_DATABASE_URL }}",
        "DBX_STORAGE_ACCESS_KEY_ID": "${{ secrets.BACKUP_R2_ACCESS_KEY_ID }}",
        "DBX_STORAGE_SECRET_ACCESS_KEY": "${{ secrets.BACKUP_R2_SECRET_ACCESS_KEY }}",
    }


def test_workflow_targets_production_storage_and_keeps_the_default_min_age() -> None:
    env = workflow()["env"]
    assert env["DBX_ENVIRONMENT"] == "production"
    assert env["DBX_STORAGE_BUCKET"] == "dbx-prod"
    assert env["DBX_STORAGE_ENDPOINT_URL"].endswith(".r2.cloudflarestorage.com")
    # The same R2 account the backups use.
    backup_env = yaml.safe_load((WORKFLOW.parent / "backup.yml").read_text())["env"]
    assert env["DBX_STORAGE_ENDPOINT_URL"] == backup_env["R2_ENDPOINT"]
    # Never below 24 h (DRO-41 notes): the job's default applies.
    assert "DBX_SWEEP_MIN_AGE_HOURS" not in WORKFLOW.read_text()
