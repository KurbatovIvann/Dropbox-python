"""Acceptance tests for DRO-51: check migrations in CI on a temporary Neon branch.

Written by QA from the issue's "Done when" criteria (ADR-010), not from the implementation:

1. For every PR touching backend/migrations/**, backend/dbx/repositories/models.py,
   alembic.ini, the Makefile or scripts/deploy/**, a CI job creates a temporary Neon branch
   from `seed`, runs `make be-migrate` against its direct (non-pooled) URL as `dbx_app`,
   checks `alembic current` is at head, then deletes the branch, also on failure or cancel.
2. The branch name is unique per run and the branch has an expiry.
3. Fork PRs never get the Neon secret: `pull_request`, no `pull_request_target`.
4. No connection string or password is printed to the log.

The workflow is parsed as YAML. The helper script runs end to end with fake `curl` and `uv`
binaries first on PATH, so nothing reaches Neon or a database.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "migrations-neon.yml"
SCRIPT = ROOT / ".github" / "scripts" / "neon-ci-branch.sh"
BASH = shutil.which("bash") or "/bin/bash"

SEED_ID = "br-seed-qa"
PASSWORD = "Qa-pa55word"  # noqa: S105 - fake credential for the test only
DIRECT_URI = (
    f"postgresql://dbx_app:{PASSWORD}@ep-qa-1.eu-central-1.aws.neon.tech/neondb?sslmode=require"
)
POOLED_URI = f"postgresql://dbx_app:{PASSWORD}@ep-qa-1-pooler.eu-central-1.aws.neon.tech/neondb"

# Fake curl: records every request, answers from $RESPONSES ("<METHOD> <path>" -> [status, body]).
FAKE_CURL = f"""#!{sys.executable}
import json, os, sys, urllib.parse
args = sys.argv[1:]
out = method = url = data = None
query = []
i = 0
while i < len(args):
    a = args[i]
    if a in ("-o", "-X", "--data", "--data-urlencode", "-H", "-w"):
        v = args[i + 1]
        if a == "-o": out = v
        elif a == "-X": method = v
        elif a == "--data": data = v
        elif a == "--data-urlencode": query.append(v)
        i += 2
        continue
    if a.startswith("http"): url = a
    i += 1
path = "/" + urllib.parse.urlparse(url).path.split("/projects/", 1)[1].partition("/")[2]
key = method + " " + path
with open(os.environ["RECORD"], "a") as f:
    f.write(json.dumps({{"key": key, "data": data, "query": query}}) + "\\n")
status, body = json.loads(os.environ["RESPONSES"]).get(key, [404, {{"message": "nope"}}])
with open(out, "w") as f:
    json.dump(body, f)
sys.stdout.write(str(status))
"""

FAKE_UV = """#!/bin/sh
case "$*" in
  "run alembic current") printf '%s\\n' "$FAKE_CURRENT" ;;
  "run alembic heads") printf '%s\\n' "$FAKE_HEADS" ;;
  *) exit 99 ;;
esac
"""


# ---------------------------------------------------------------- helpers


def load_workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW_PATH.read_text())
    assert isinstance(data, dict)
    return data


def triggers() -> dict[str, Any]:
    wf = load_workflow()
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    on = wf.get("on", wf.get(True))
    assert isinstance(on, dict), "the workflow must declare its triggers as a mapping"
    return on


def jobs() -> dict[str, dict[str, Any]]:
    result = load_workflow()["jobs"]
    assert isinstance(result, dict)
    return result


def needs(job: dict[str, Any]) -> list[str]:
    value = job.get("needs", [])
    return [value] if isinstance(value, str) else list(value)


def run_lines(job: dict[str, Any]) -> list[str]:
    return [str(step.get("run", "")) for step in job.get("steps", [])]


def job_running(fragment: str) -> tuple[str, dict[str, Any]]:
    """The single job with a step whose `run` contains the fragment."""
    found = [(n, j) for n, j in jobs().items() if any(fragment in r for r in run_lines(j))]
    assert len(found) == 1, f"expected one job running {fragment!r}, found {[n for n, _ in found]}"
    return found[0]


def script(
    tmp_path: Path, *args: str, responses: dict[str, Any] | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("curl", FAKE_CURL), ("uv", FAKE_UV)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RECORD": str(tmp_path / "requests.jsonl"),
        "RESPONSES": json.dumps(responses or {}),
        "NEON_API_KEY": "napi_qa_key",
        "NEON_PROJECT_ID": "qa-project",
        "NEON_SEED_BRANCH": SEED_ID,
        "GITHUB_OUTPUT": str(tmp_path / "github_output"),
    }
    return subprocess.run(  # noqa: S603 - fixed argv, test-only environment
        [BASH, str(SCRIPT), *args],
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def requests(tmp_path: Path) -> list[dict[str, Any]]:
    record = tmp_path / "requests.jsonl"
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]


def unmasked_output(result: subprocess.CompletedProcess[str]) -> str:
    """Log text minus `::add-mask::` lines, which GitHub swallows and uses to redact."""
    lines = (result.stdout + result.stderr).splitlines()
    return "\n".join(line for line in lines if not line.startswith("::add-mask::"))


CREATE_OK = {
    "POST /branches": [201, {"branch": {"id": "br-ci-qa"}, "operations": [{"id": "op-qa"}]}],
    "GET /operations/op-qa": [200, {"operation": {"status": "finished"}}],
}


# ---------------------------------------------------------------- criterion 1: trigger


@pytest.mark.parametrize(
    "path",
    [
        "backend/migrations/versions/0007_add_column.py",
        "backend/migrations/env.py",
        "backend/dbx/repositories/models.py",
        "alembic.ini",
        "Makefile",
        "scripts/deploy/migrate.sh",
        "scripts/deploy/nested/dir/step.py",
    ],
)
def test_c1_runs_for_every_pr_touching_a_listed_path(path: str) -> None:
    pr = triggers()["pull_request"]
    patterns = pr["paths"]
    assert "paths-ignore" not in pr

    def matches(pattern: str) -> bool:
        regex = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
        return re.fullmatch(regex, path) is not None

    assert any(matches(p) for p in patterns), f"{path} does not trigger the workflow"


def test_c1_pull_request_has_no_type_filter_that_skips_pushes_to_the_pr() -> None:
    pr = triggers()["pull_request"]
    types = pr.get("types")
    assert types is None or {"opened", "synchronize", "reopened"} <= set(types)


# ---------------------------------------------------------------- criterion 1: create from seed


def test_c1_create_branches_from_the_seed_branch(tmp_path: Path) -> None:
    result = script(tmp_path, "create", "ci/pr-29-111-1", responses=CREATE_OK)
    assert result.returncode == 0, result.stderr
    post = next(r for r in requests(tmp_path) if r["key"] == "POST /branches")
    branch = json.loads(post["data"])["branch"]
    assert branch["parent_id"] == SEED_ID
    assert "branch_id=br-ci-qa" in (tmp_path / "github_output").read_text()


def test_c1_workflow_creates_from_the_seed_variable() -> None:
    _, create = job_running("neon-ci-branch.sh create")
    step = next(s for s in create["steps"] if "neon-ci-branch.sh create" in s.get("run", ""))
    assert "vars.NEON_SEED_BRANCH" in str(step.get("env", {})) + str(create.get("env", {}))


# ---------------------------------------------------------------- criterion 1: migrate


def test_c1_migrate_runs_make_be_migrate_on_the_url_from_neon() -> None:
    _, migrate = job_running("make be-migrate")
    runs = run_lines(migrate)
    fetch = next(i for i, r in enumerate(runs) if "neon-ci-branch.sh url" in r)
    make = next(i for i, r in enumerate(runs) if "make be-migrate" in r)
    assert fetch < make, "the URL must be fetched before make be-migrate"
    assert "DBX_MIGRATIONS_DATABASE_URL" in runs[make]


def test_c1_url_asks_neon_for_the_direct_dbx_app_url(tmp_path: Path) -> None:
    responses = {"GET /connection_uri": [200, {"uri": DIRECT_URI}]}
    out = tmp_path / "url"
    result = script(tmp_path, "url", "br-ci-qa", str(out), responses=responses)
    assert result.returncode == 0, result.stderr
    query = requests(tmp_path)[0]["query"]
    assert "role_name=dbx_app" in query
    assert "pooled=false" in query
    assert "branch_id=br-ci-qa" in query
    assert out.read_text() == DIRECT_URI
    assert out.stat().st_mode & 0o077 == 0, "the URL file must not be readable by others"


def test_c1_url_never_hands_alembic_a_pooled_url(tmp_path: Path) -> None:
    responses = {"GET /connection_uri": [200, {"uri": POOLED_URI}]}
    out = tmp_path / "url"
    result = script(tmp_path, "url", "br-ci-qa", str(out), responses=responses)
    assert result.returncode != 0
    assert not out.exists() or out.read_text() == ""


# ---------------------------------------------------------------- criterion 1: head check


def test_c1_head_is_checked_after_migrating() -> None:
    _, migrate = job_running("make be-migrate")
    runs = run_lines(migrate)
    make = next(i for i, r in enumerate(runs) if "make be-migrate" in r)
    check = [i for i, r in enumerate(runs) if "verify-head" in r or "alembic current" in r]
    assert check and min(check) > make, "alembic current must be checked after migrating"
    assert "DBX_MIGRATIONS_DATABASE_URL" in runs[min(check)]


@pytest.mark.parametrize(
    ("current", "heads", "passes"),
    [
        ("abc123 (head)", "abc123 (head)", True),
        ("", "abc123 (head)", False),
        ("0001old", "abc123 (head)", False),
        ("abc123 (head)", "abc123 (head)\ndef456 (head)", False),
    ],
)
def test_c1_head_check_fails_unless_current_is_head(
    tmp_path: Path, current: str, heads: str, passes: bool
) -> None:
    result = script(tmp_path, "verify-head", FAKE_CURRENT=current, FAKE_HEADS=heads)
    assert (result.returncode == 0) is passes, result.stdout + result.stderr


# ---------------------------------------------------------------- criterion 1: always delete


def test_c1_cleanup_runs_after_both_jobs_even_on_failure_or_cancel() -> None:
    name, cleanup = job_running("neon-ci-branch.sh delete")
    create_name, _ = job_running("neon-ci-branch.sh create")
    migrate_name, _ = job_running("make be-migrate")
    assert {create_name, migrate_name} <= set(needs(cleanup)), name
    condition = str(cleanup.get("if", ""))
    assert "always()" in condition, "without always() a failed or cancelled run skips cleanup"
    assert "cancelled()" not in condition.replace("!cancelled()", "")


def test_c1_cleanup_targets_the_same_branch_name_as_create() -> None:
    _, create = job_running("neon-ci-branch.sh create")
    _, cleanup = job_running("neon-ci-branch.sh delete")
    created = next(r for r in run_lines(create) if "create" in r).split("create", 1)[1].strip()
    deleted = next(r for r in run_lines(cleanup) if "delete" in r).split("delete", 1)[1].strip()
    assert created == deleted


def test_c1_delete_removes_the_branch(tmp_path: Path) -> None:
    responses = {
        "GET /branches": [200, {"branches": [{"id": "br-ci-qa", "name": "ci/pr-29-111-1"}]}],
        "DELETE /branches/br-ci-qa": [200, {"branch": {"id": "br-ci-qa"}}],
    }
    result = script(tmp_path, "delete", "ci/pr-29-111-1", responses=responses)
    assert result.returncode == 0, result.stderr
    assert "DELETE /branches/br-ci-qa" in [r["key"] for r in requests(tmp_path)]


def test_c1_delete_after_a_failed_create_is_not_an_error(tmp_path: Path) -> None:
    responses = {"GET /branches": [200, {"branches": []}]}
    result = script(tmp_path, "delete", "ci/pr-29-111-1", responses=responses)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- criterion 2: unique + expiry


def test_c2_branch_name_is_unique_per_pr_and_run() -> None:
    wf = load_workflow()
    _, create = job_running("neon-ci-branch.sh create")
    env = {**wf.get("env", {}), **create.get("env", {})}
    run = next(r for r in run_lines(create) if "neon-ci-branch.sh create" in r)
    var = re.search(r"\$\{?(\w+)\}?", run.split("create", 1)[1])
    assert var, "the create step must pass a branch name"
    name = str(env.get(var.group(1), run))
    assert "github.event.pull_request.number" in name
    assert "github.run_id" in name


def test_c2_branch_is_created_with_an_expiry(tmp_path: Path) -> None:
    before = datetime.now(UTC)
    result = script(tmp_path, "create", "ci/pr-29-111-1", responses=CREATE_OK)
    assert result.returncode == 0, result.stderr
    post = next(r for r in requests(tmp_path) if r["key"] == "POST /branches")
    expires = datetime.fromisoformat(json.loads(post["data"])["branch"]["expires_at"])
    assert before < expires <= before + timedelta(days=1), "expiry must be a short safety net"


# ---------------------------------------------------------------- criterion 3: forks


def test_c3_only_pull_request_triggers_never_pull_request_target() -> None:
    on = triggers()
    assert "pull_request_target" not in on
    assert set(on) == {"pull_request"}, f"unexpected triggers: {sorted(on)}"


def test_c3_every_job_with_the_neon_secret_is_skipped_for_forks() -> None:
    all_jobs = jobs()

    def guarded(name: str) -> bool:
        job = all_jobs[name]
        if "github.event.pull_request.head.repo.full_name == github.repository" in str(
            job.get("if", "")
        ):
            return True
        # A job without always()/failure() is skipped when a job it needs is skipped.
        cond = str(job.get("if", ""))
        if any(f in cond for f in ("always()", "failure()", "cancelled()")):
            return False
        return any(guarded(n) for n in needs(job))

    for name, job in all_jobs.items():
        if "secrets.NEON_API_KEY" in json.dumps(job):
            assert guarded(name), f"job {name} could run on a fork PR"


def test_c3_create_refuses_to_run_without_the_secret(tmp_path: Path) -> None:
    result = script(tmp_path, "create", "ci/pr-29-111-1", responses=CREATE_OK, NEON_API_KEY="")
    assert result.returncode != 0
    assert requests(tmp_path) == []


# ---------------------------------------------------------------- criterion 4: no secrets in log


def test_c4_url_command_prints_no_connection_string_or_password(tmp_path: Path) -> None:
    responses = {"GET /connection_uri": [200, {"uri": DIRECT_URI}]}
    result = script(tmp_path, "url", "br-ci-qa", str(tmp_path / "url"), responses=responses)
    assert result.returncode == 0, result.stderr
    log = unmasked_output(result)
    assert PASSWORD not in log
    assert "postgresql://" not in log
    masks = [ln for ln in result.stdout.splitlines() if ln.startswith("::add-mask::")]
    assert f"::add-mask::{PASSWORD}" in masks, "the password must be masked for later steps"


def test_c4_neon_errors_do_not_echo_the_response_body(tmp_path: Path) -> None:
    responses = {
        "GET /connection_uri": [500, {"message": "internal", "uri": DIRECT_URI}],
    }
    result = script(tmp_path, "url", "br-ci-qa", str(tmp_path / "url"), responses=responses)
    assert result.returncode != 0
    assert PASSWORD not in result.stdout + result.stderr


def test_c4_api_key_is_never_printed(tmp_path: Path) -> None:
    result = script(tmp_path, "create", "ci/pr-29-111-1", responses=CREATE_OK)
    assert "napi_qa_key" not in result.stdout + result.stderr


def test_c4_workflow_never_prints_the_url_or_secret() -> None:
    for name, job in jobs().items():
        for step in job.get("steps", []):
            run = str(step.get("run", ""))
            assert "set -x" not in run, f"{name}: tracing would print the URL"
            for line in run.splitlines():
                if "migrations-url" in line and "cat" in line:
                    assert "$(cat" in line, f"{name}: the URL file is printed: {line}"
                if re.search(r"\b(echo|printf)\b", line):
                    assert "secrets." not in line
                    assert "DATABASE_URL" not in line, f"{name}: prints the URL: {line}"
            assert "secrets." not in run, f"{name}: secrets belong in env, not inline in run"
