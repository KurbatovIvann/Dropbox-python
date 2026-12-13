"""Unit tests for .github/scripts/neon-ci-branch.sh (DRO-51).

The script runs with a fake `curl` (and, for verify-head, a fake `uv`) first on PATH, so
nothing reaches Neon or a database. The fake curl answers from a table of canned responses
keyed by "<METHOD> <path>" and records each request.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "neon-ci-branch.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "migrations-neon.yml"
BASH = shutil.which("bash") or "/bin/bash"
PROJECT = "round-sound-1"
SEED = "br-seed-1"
FAKE_PASSWORD = "s3cr%2Ft"  # noqa: S105 - fake, URL-encoded "s3cr/t"
DIRECT = (
    f"postgresql://dbx_app:{FAKE_PASSWORD}@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require"
)
POOLED = f"postgresql://dbx_app:{FAKE_PASSWORD}@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"

FAKE_CURL = f"""#!{sys.executable}
import json, os, sys, urllib.parse
args = sys.argv[1:]
out = method = url = None
data = None
query = []
i = 0
while i < len(args):
    a = args[i]
    if a == "-o": out = args[i + 1]; i += 2; continue
    if a == "-X": method = args[i + 1]; i += 2; continue
    if a == "--data": data = args[i + 1]; i += 2; continue
    if a == "--data-urlencode": query.append(args[i + 1]); i += 2; continue
    if a in ("-H", "-w"): i += 2; continue
    if a.startswith("http"): url = a
    i += 1
path = urllib.parse.urlparse(url).path.split("/projects/", 1)[1].split("/", 1)
key = method + " /" + (path[1] if len(path) > 1 else "")
with open(os.environ["RECORD"], "a") as f:
    f.write(json.dumps({{"key": key, "url": url, "data": data, "query": query}}) + "\\n")
status, body = json.loads(os.environ["RESPONSES"]).get(key, [404, {{"message": "not found"}}])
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


def run(
    tmp_path: Path,
    *args: str,
    responses: Any = None,  # dict of "<METHOD> <path>" -> [status, body]
    **env: str,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("curl", FAKE_CURL), ("uv", FAKE_UV)):
        fake = bin_dir / name
        fake.write_text(body)
        fake.chmod(0o755)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RECORD": str(tmp_path / "calls.jsonl"),
        "RESPONSES": json.dumps(responses or {}),
        "NEON_API_KEY": "napi_test",
        "NEON_PROJECT_ID": PROJECT,
        "NEON_SEED_BRANCH": SEED,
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


def calls(tmp_path: Path) -> list[dict[str, Any]]:
    record = tmp_path / "calls.jsonl"
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]


CREATED = {
    "POST /branches": [
        201,
        {"branch": {"id": "br-ci-1"}, "operations": [{"id": "op-1"}, {"id": "op-2"}]},
    ],
    "GET /operations/op-1": [200, {"operation": {"status": "finished"}}],
    "GET /operations/op-2": [200, {"operation": {"status": "finished"}}],
}


def test_create_branches_from_seed_with_compute_and_expiry(tmp_path: Path) -> None:
    result = run(tmp_path, "create", "ci/pr-7-123-1", responses=CREATED)
    assert result.returncode == 0, result.stderr
    post = calls(tmp_path)[0]
    assert post["key"] == "POST /branches"
    assert f"/projects/{PROJECT}/branches" in post["url"]
    body = json.loads(post["data"])
    assert body["branch"]["name"] == "ci/pr-7-123-1"
    assert body["branch"]["parent_id"] == SEED
    assert body["branch"]["expires_at"].endswith("Z")
    assert body["endpoints"] == [{"type": "read_write"}]
    assert [c["key"] for c in calls(tmp_path)[1:]] == [
        "GET /operations/op-1",
        "GET /operations/op-2",
    ]
    assert (tmp_path / "github_output").read_text() == "branch_id=br-ci-1\n"


def test_create_resolves_a_parent_given_by_name(tmp_path: Path) -> None:
    branches = [{"id": "br-other", "name": "seed-old"}, {"id": "br-seed-9", "name": "seed"}]
    responses = CREATED | {"GET /branches": [200, {"branches": branches}]}
    result = run(tmp_path, "create", "ci/pr-7-123-1", responses=responses, NEON_SEED_BRANCH="seed")
    assert result.returncode == 0, result.stderr
    lookup, post = calls(tmp_path)[:2]
    assert lookup["query"] == ["search=seed"]
    assert json.loads(post["data"])["branch"]["parent_id"] == "br-seed-9"


def test_create_fails_when_the_parent_name_is_unknown(tmp_path: Path) -> None:
    responses = CREATED | {"GET /branches": [200, {"branches": []}]}
    result = run(tmp_path, "create", "ci/pr-7-123-1", responses=responses, NEON_SEED_BRANCH="seed")
    assert result.returncode == 1
    assert "no Neon branch named 'seed'" in result.stderr
    assert [c["key"] for c in calls(tmp_path)] == ["GET /branches"]


def test_create_fails_when_an_operation_fails(tmp_path: Path) -> None:
    responses = CREATED | {"GET /operations/op-2": [200, {"operation": {"status": "failed"}}]}
    result = run(tmp_path, "create", "ci/pr-7-123-1", responses=responses)
    assert result.returncode == 1
    assert "op-2" in result.stderr
    # The id is reported before waiting, so cleanup can still find the branch.
    assert "branch_id=br-ci-1" in (tmp_path / "github_output").read_text()


def test_create_surfaces_the_neon_error(tmp_path: Path) -> None:
    responses = {"POST /branches": [422, {"message": "branches limit exceeded"}]}
    result = run(tmp_path, "create", "ci/pr-7-123-1", responses=responses)
    assert result.returncode == 1
    assert "HTTP 422 branches limit exceeded" in result.stderr
    assert not (tmp_path / "github_output").exists()


@pytest.mark.parametrize("name", ["preview/main", "main", "ci/", "ci/a b", "ci/../x", "seed"])
def test_only_ci_names_are_created_or_deleted(tmp_path: Path, name: str) -> None:
    for command in ("create", "delete"):
        result = run(tmp_path, command, name, responses=CREATED)
        assert result.returncode == 1, (command, name)
        assert "refusing branch name" in result.stderr
    assert calls(tmp_path) == []


@pytest.mark.parametrize("missing", ["NEON_API_KEY", "NEON_PROJECT_ID"])
def test_api_commands_need_the_key_and_project(tmp_path: Path, missing: str) -> None:
    result = run(tmp_path, "delete", "ci/pr-7-123-1", **{missing: ""})
    assert result.returncode == 1
    assert f"{missing} is not set" in result.stderr
    assert calls(tmp_path) == []


def url_responses(uri: str) -> dict[str, Any]:
    return {"GET /connection_uri": [200, {"uri": uri}]}


def test_url_writes_the_direct_dbx_app_url_masked(tmp_path: Path) -> None:
    target = tmp_path / "url"
    result = run(tmp_path, "url", "br-ci-1", str(target), responses=url_responses(DIRECT))
    assert result.returncode == 0, result.stderr
    assert target.read_text() == DIRECT
    assert target.stat().st_mode & 0o077 == 0
    query = calls(tmp_path)[0]["query"]
    assert query == [
        "branch_id=br-ci-1",
        "database_name=neondb",
        "role_name=dbx_app",
        "pooled=false",
    ]
    masks = [line for line in result.stdout.splitlines() if line.startswith("::add-mask::")]
    assert masks == [f"::add-mask::{DIRECT}", f"::add-mask::{FAKE_PASSWORD}", "::add-mask::s3cr/t"]
    # Masks come first; nothing else on stdout or stderr carries the secret.
    assert result.stdout.splitlines()[: len(masks)] == masks
    rest = "\n".join(result.stdout.splitlines()[len(masks) :]) + result.stderr
    assert "s3cr" not in rest


def test_url_refuses_a_pooler_host(tmp_path: Path) -> None:
    target = tmp_path / "url"
    result = run(tmp_path, "url", "br-ci-1", str(target), responses=url_responses(POOLED))
    assert result.returncode == 1
    assert "pooler" in result.stderr
    assert not target.exists()
    assert "s3cr" not in result.stderr


@pytest.mark.parametrize("branch_id", ["", "main", "br-x;rm", "../br-x"])
def test_url_needs_a_branch_id(tmp_path: Path, branch_id: str) -> None:
    result = run(tmp_path, "url", branch_id, str(tmp_path / "url"))
    assert result.returncode == 1
    assert calls(tmp_path) == []


def test_delete_removes_only_the_exact_name(tmp_path: Path) -> None:
    branches = [
        {"id": "br-a", "name": "ci/pr-7-123-1"},
        {"id": "br-b", "name": "ci/pr-7-123-10"},
    ]
    responses = {
        "GET /branches": [200, {"branches": branches}],
        "DELETE /branches/br-a": [200, {"branch": {"id": "br-a"}}],
    }
    result = run(tmp_path, "delete", "ci/pr-7-123-1", responses=responses)
    assert result.returncode == 0, result.stderr
    keys = [c["key"] for c in calls(tmp_path)]
    assert keys == ["GET /branches", "DELETE /branches/br-a"]
    assert calls(tmp_path)[0]["query"] == ["search=ci/pr-7-123-1"]


def test_delete_is_a_no_op_when_the_branch_is_gone(tmp_path: Path) -> None:
    responses = {"GET /branches": [200, {"branches": []}]}
    result = run(tmp_path, "delete", "ci/pr-7-123-1", responses=responses)
    assert result.returncode == 0, result.stderr
    assert "nothing to delete" in result.stdout


def test_delete_fails_when_neon_refuses(tmp_path: Path) -> None:
    responses = {
        "GET /branches": [200, {"branches": [{"id": "br-a", "name": "ci/pr-7-123-1"}]}],
        "DELETE /branches/br-a": [500, {"message": "boom"}],
    }
    result = run(tmp_path, "delete", "ci/pr-7-123-1", responses=responses)
    assert result.returncode == 1
    assert "HTTP 500" in result.stderr


@pytest.mark.parametrize(
    ("current", "heads", "ok"),
    [
        ("0002 (head)", "0002 (head)", True),
        ("0001", "0002 (head)", False),
        ("", "0002 (head)", False),
        ("0002 (head)", "0002 (head)\n0003 (head)", False),
    ],
)
def test_verify_head(tmp_path: Path, current: str, heads: str, ok: bool) -> None:
    result = run(tmp_path, "verify-head", FAKE_CURRENT=current, FAKE_HEADS=heads)
    assert (result.returncode == 0) is ok, result.stdout + result.stderr


def test_workflow_contract() -> None:
    text = WORKFLOW.read_text()
    trigger = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert trigger.startswith("  pull_request:\n")
    assert "pull_request_target" not in trigger
    for path in (
        "backend/migrations/**",
        "backend/dbx/repositories/models.py",
        "alembic.ini",
        "Makefile",
        "scripts/deploy/**",
    ):
        assert f"      - {path}\n" in text
    assert "make be-migrate" in text
    assert (
        "if: always() && github.event.pull_request.head.repo.full_name == github.repository" in text
    )
    assert (
        "NEON_BRANCH_NAME: ci/pr-${{ github.event.pull_request.number }}-${{ github.run_id }}"
        in text
    )
