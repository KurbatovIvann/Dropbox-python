"""Unit tests for scripts/deploy/backup.sh and .github/workflows/backup.yml (DRO-25).

The script runs with fake `psql`, `pg_dump`, `pg_restore`, `aws` and `curl` first on PATH, so
nothing reaches a database, R2 or Neon. The fake `aws` keeps the bucket in a directory; the
fake `psql` plays the backup session (it sets the `\\setenv` variables from FAKE_* values and runs
`\\!` lines through sh), and every fake records its arguments and environment in calls.jsonl.
"""

from __future__ import annotations

import hashlib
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
SCRIPT = ROOT / "scripts" / "deploy" / "backup.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "backup.yml"
BASH = shutil.which("bash") or "/bin/bash"
PASSWORD = "s3cr%2Ft"  # noqa: S105 - fake, URL-encoded "s3cr/t"
PROD_HOST = "ep-prod-1.eu-central-1.aws.neon.tech"
BRANCH_HOST = "ep-restore-2.eu-central-1.aws.neon.tech"
DB_URL = f"postgresql://dbx_migrator:{PASSWORD}@{PROD_HOST}/neondb?sslmode=require"
POOLED = f"postgresql://dbx_migrator:{PASSWORD}@ep-prod-1-pooler.eu-central-1.aws.neon.tech/neondb"
R2_KEY = "fake-r2-access-key"
R2_SECRET = "fake-r2-secret-value"  # noqa: S105 - fake value
NEON_KEY = "fake-neon-api-key"
SECRETS = (PASSWORD, "s3cr/t", R2_SECRET, NEON_KEY)
TODAY = "2026-12-14"
BRANCH = "br-restore-1"

RECORDER = """
import json, os, sys
def record(name, extra=None):
    entry = {"tool": name, "args": sys.argv[1:], "env": {
        k: os.environ.get(k) for k in (
            "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION",
            "DATABASE_URL_MIGRATIONS", "NEON_API_KEY")}}
    entry.update(extra or {})
    with open(os.environ["RECORD"], "a") as f:
        f.write(json.dumps(entry) + "\\n")
"""

FAKE_PSQL = f"""#!{sys.executable}
{RECORDER}
import subprocess
args = sys.argv[1:]
if os.environ.get("FAKE_PSQL_FAIL"):
    record("psql"); sys.exit(3)
if "-c" in args:
    record("psql", {{"sql": args[args.index("-c") + 1]}})
    print(os.environ.get("FAKE_RESTORED", "3 5")); sys.exit(0)
script = sys.stdin.read()
record("psql", {{"script": script}})
values = {{"snapshot": "00000003-00000004-1",
          "server_major": os.environ.get("FAKE_SERVER_MAJOR", "18"),
          "server_version": os.environ.get("FAKE_SERVER_MAJOR", "18") + ".1",
          "users": os.environ.get("FAKE_USERS", "3"), "nodes": os.environ.get("FAKE_NODES", "5")}}
env = dict(os.environ)
for line in script.splitlines():
    if line.startswith("\\\\setenv "):
        _, name, ref = line.split()
        env[name] = values[ref.lstrip(":")]
    elif line.startswith("\\\\! "):
        subprocess.run(["sh", "-c", line[3:]], env=env, check=False)
"""

FAKE_PG_DUMP = f"""#!{sys.executable}
{RECORDER}
args = sys.argv[1:]
if args == ["--version"]:
    print("pg_dump (PostgreSQL) " + os.environ.get("FAKE_CLIENT_MAJOR", "18") + ".1"); sys.exit(0)
record("pg_dump", {{"snapshot_env": os.environ.get("DBX_SNAPSHOT")}})
if os.environ.get("FAKE_DUMP_FAIL"):
    sys.exit(1)
out = [a.split("=", 1)[1] for a in args if a.startswith("--file=")][0]
with open(out, "wb") as f:
    f.write(b"PGDMP fake dump")
"""

FAKE_PG_RESTORE = f"""#!{sys.executable}
{RECORDER}
record("pg_restore")
sys.exit(int(os.environ.get("FAKE_RESTORE_EXIT", "0")))
"""

FAKE_AWS = f"""#!{sys.executable}
{RECORDER}
import shutil
from pathlib import Path
args = sys.argv[1:]
record("aws")
assert args[0] == "--endpoint-url", args
args = args[2:]
bucket = Path(os.environ["BUCKET_DIR"])
def opt(name):
    return args[args.index(name) + 1]
def obj(url):
    b, _, key = url[len("s3://"):].partition("/")
    assert b == "dbx-prod", b
    return bucket / key
if os.environ.get("FAKE_AWS_FAIL") == " ".join(args[:2]):
    sys.exit(1)
if args[:2] == ["s3", "cp"]:
    src, dst = args[2], args[3]
    if dst.startswith("s3://"):
        obj(dst).parent.mkdir(parents=True, exist_ok=True); shutil.copy(src, obj(dst))
    else:
        shutil.copy(obj(src), dst)
elif args[:2] == ["s3", "rm"]:
    obj(args[2]).unlink()
elif args[:2] == ["s3api", "list-objects-v2"]:
    keys = sorted(str(p.relative_to(bucket)) for p in bucket.rglob("*") if p.is_file())
    keys = [k for k in keys if k.startswith(opt("--prefix"))]
    print(json.dumps({{"Contents": [{{"Key": k}} for k in keys]}} if keys else {{}}))
elif args[:2] == ["s3api", "head-object"]:
    size = os.environ.get("FAKE_SIZE") or (bucket / opt("--key")).stat().st_size
    print(json.dumps({{"ContentLength": int(size)}}))
else:
    sys.exit(9)
"""

FAKE_CURL = f"""#!{sys.executable}
{RECORDER}
import urllib.parse
args = sys.argv[1:]
record("curl")
out = args[args.index("-o") + 1]
url = [a for a in args if a.startswith("http")][0]
path = "/" + urllib.parse.urlparse(url).path.split("/projects/", 1)[1].split("/", 1)[1]
status, body = json.loads(os.environ["NEON"]).get(path, [404, {{"message": "not found"}}])
with open(out, "w") as f:
    json.dump(body, f)
sys.stdout.write(str(status))
"""

FAKES = {
    "psql": FAKE_PSQL,
    "pg_dump": FAKE_PG_DUMP,
    "pg_restore": FAKE_PG_RESTORE,
    "aws": FAKE_AWS,
    "curl": FAKE_CURL,
}


def neon(
    name: str = "ci/restore-1-1",
    host: str = BRANCH_HOST,
    **branch: Any,
) -> dict[str, Any]:
    return {
        f"/branches/{BRANCH}": [200, {"branch": {"id": BRANCH, "name": name, **branch}}],
        f"/branches/{BRANCH}/endpoints": [
            200,
            {"endpoints": [{"type": "read_write", "host": host}]},
        ],
    }


def run(
    tmp_path: Path, *args: str, responses: dict[str, Any] | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in FAKES.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "bucket").mkdir(exist_ok=True)
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "RECORD": str(tmp_path / "calls.jsonl"),
        "BUCKET_DIR": str(tmp_path / "bucket"),
        "NEON": json.dumps(responses if responses is not None else neon()),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "BACKUP_TODAY": TODAY,
        "DATABASE_URL_MIGRATIONS": DB_URL,
        "BACKUP_R2_ACCESS_KEY_ID": R2_KEY,
        "BACKUP_R2_SECRET_ACCESS_KEY": R2_SECRET,
        "R2_ENDPOINT": "https://acct.r2.cloudflarestorage.com",
        "BACKUP_BUCKET": "dbx-prod",
        "BACKUP_PREFIX": "backups/",
        "NEON_API_KEY": NEON_KEY,
        "NEON_PROJECT_ID": "round-sound-1",
    }
    base.update(env)
    return subprocess.run(  # noqa: S603 - fixed script, test-controlled args
        [BASH, str(SCRIPT), *args],
        env=base,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def calls(tmp_path: Path, tool: str) -> list[dict[str, Any]]:
    record = tmp_path / "calls.jsonl"
    if not record.exists():
        return []
    entries = [json.loads(line) for line in record.read_text().splitlines()]
    return [e for e in entries if e["tool"] == tool]


def bucket_keys(tmp_path: Path) -> set[str]:
    bucket = tmp_path / "bucket"
    return {str(p.relative_to(bucket)) for p in bucket.rglob("*") if p.is_file()}


def put(tmp_path: Path, key: str, data: bytes = b"x") -> None:
    path = tmp_path / "bucket" / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def assert_no_secret(result: subprocess.CompletedProcess[str]) -> None:
    for line in (result.stdout + result.stderr).splitlines():
        if line.startswith("::add-mask::"):
            continue
        for secret in SECRETS:
            assert secret not in line, line


def put_backup(tmp_path: Path, date: str, users: int = 3, nodes: int = 5) -> None:
    data = b"PGDMP " + date.encode()
    put(tmp_path, f"backups/{date}.dump", data)
    meta = {
        "date": date,
        "counts": {"users": users, "nodes": nodes},
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    put(tmp_path, f"backups/{date}.json", json.dumps(meta).encode())


# ---------------------------------------------------------------- dump


def test_dump_records_counts_from_the_snapshot_pg_dump_uses(tmp_path: Path) -> None:
    result = run(tmp_path, "dump", FAKE_USERS="7", FAKE_NODES="42")
    assert result.returncode == 0, result.stdout + result.stderr
    meta = json.loads((tmp_path / "backup.json").read_text())
    assert meta["counts"] == {"users": 7, "nodes": 42}
    assert meta["date"] == TODAY
    assert meta["server_major"] == 18
    assert meta["pg_dump_major"] == 18
    dump = (tmp_path / "backup.dump").read_bytes()
    assert meta["sha256"] == hashlib.sha256(dump).hexdigest()
    assert meta["size"] == len(dump)

    session = calls(tmp_path, "psql")[0]["script"]
    assert "BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;" in session
    assert "pg_export_snapshot()" in session
    # pg_dump runs inside the session, before it commits, with the exported snapshot.
    assert session.index("\\!") < session.index("COMMIT;")
    (dump_call,) = calls(tmp_path, "pg_dump")
    assert "--format=custom" in dump_call["args"]
    assert "--snapshot=00000003-00000004-1" in dump_call["args"]
    assert f"--dbname={DB_URL}" in dump_call["args"]
    assert_no_secret(result)


def test_dump_masks_the_url_and_both_forms_of_the_password(tmp_path: Path) -> None:
    result = run(tmp_path, "dump")
    masks = {line for line in result.stdout.splitlines() if line.startswith("::add-mask::")}
    assert {f"::add-mask::{DB_URL}", f"::add-mask::{PASSWORD}", "::add-mask::s3cr/t"} <= masks
    # The mask comes before any other output.
    assert result.stdout.startswith("::add-mask::")


def test_dump_hides_the_url_from_child_processes(tmp_path: Path) -> None:
    run(tmp_path, "dump")
    for tool in ("psql", "pg_dump"):
        assert all(c["env"]["DATABASE_URL_MIGRATIONS"] is None for c in calls(tmp_path, tool))


@pytest.mark.parametrize("url", ["", POOLED])
def test_dump_refuses_a_missing_or_pooled_url(tmp_path: Path, url: str) -> None:
    result = run(tmp_path, "dump", DATABASE_URL_MIGRATIONS=url)
    assert result.returncode != 0
    assert "DATABASE_URL_MIGRATIONS" in result.stderr
    assert calls(tmp_path, "psql") == []
    assert_no_secret(result)


def test_dump_refuses_a_server_newer_than_pg_dump(tmp_path: Path) -> None:
    result = run(tmp_path, "dump", FAKE_SERVER_MAJOR="19")
    assert result.returncode != 0
    assert "raise PG_MAJOR" in result.stdout + result.stderr
    assert calls(tmp_path, "pg_dump") == []
    assert not (tmp_path / "backup.json").exists()


@pytest.mark.parametrize("fail", ["pg_dump", "psql"])
def test_a_failed_dump_writes_no_backup(tmp_path: Path, fail: str) -> None:
    result = run(
        tmp_path,
        "dump",
        FAKE_DUMP_FAIL="1" if fail == "pg_dump" else "",
        FAKE_PSQL_FAIL="1" if fail == "psql" else "",
    )
    assert result.returncode != 0
    assert not (tmp_path / "backup.json").exists()
    assert_no_secret(result)


# ---------------------------------------------------------------- upload


def dumped(tmp_path: Path) -> None:
    assert run(tmp_path, "dump").returncode == 0


def test_upload_writes_dump_then_sidecar_under_the_date(tmp_path: Path) -> None:
    dumped(tmp_path)
    result = run(tmp_path, "upload")
    assert result.returncode == 0, result.stdout + result.stderr
    assert bucket_keys(tmp_path) == {f"backups/{TODAY}.dump", f"backups/{TODAY}.json"}
    cps = [c["args"] for c in calls(tmp_path, "aws") if c["args"][2:4] == ["s3", "cp"]]
    assert [a[5].rsplit("/", 1)[1] for a in cps] == [f"{TODAY}.dump", f"{TODAY}.json"]
    for c in calls(tmp_path, "aws"):
        assert c["env"]["AWS_ACCESS_KEY_ID"] == R2_KEY
        assert c["env"]["AWS_DEFAULT_REGION"] == "auto"
    assert_no_secret(result)


def test_upload_keeps_fourteen_days_and_touches_nothing_else(tmp_path: Path) -> None:
    dumped(tmp_path)
    kept = ["2026-12-01", "2026-12-13"]  # today - 13 days is the oldest kept
    gone = ["2026-11-30", "2026-01-01"]
    for d in kept + gone:
        put_backup(tmp_path, d)
    others = {"backups/notes.txt", "backups/2020-01-01.dump.bak", "other/2020-01-01.dump"}
    for key in others:
        put(tmp_path, key)
    result = run(tmp_path, "upload")
    assert result.returncode == 0, result.stdout + result.stderr
    keys = bucket_keys(tmp_path)
    for d in [*kept, TODAY]:
        assert {f"backups/{d}.dump", f"backups/{d}.json"} <= keys
    for d in gone:
        assert f"backups/{d}.dump" not in keys
        assert f"backups/{d}.json" not in keys
    assert others <= keys


def test_upload_never_prunes_when_the_copy_in_r2_is_wrong(tmp_path: Path) -> None:
    dumped(tmp_path)
    put_backup(tmp_path, "2026-01-01")
    result = run(tmp_path, "upload", FAKE_SIZE="1")
    assert result.returncode != 0
    assert "backups/2026-01-01.dump" in bucket_keys(tmp_path)


def test_upload_needs_the_r2_secrets(tmp_path: Path) -> None:
    dumped(tmp_path)
    result = run(tmp_path, "upload", BACKUP_R2_SECRET_ACCESS_KEY="")
    assert result.returncode != 0
    assert "BACKUP_R2_SECRET_ACCESS_KEY" in result.stderr
    assert calls(tmp_path, "aws") == []


def test_upload_without_a_dump_fails(tmp_path: Path) -> None:
    result = run(tmp_path, "upload")
    assert result.returncode != 0
    assert bucket_keys(tmp_path) == set()


def test_failed_upload_fails_and_prunes_nothing(tmp_path: Path) -> None:
    dumped(tmp_path)
    put_backup(tmp_path, "2026-01-01")
    result = run(tmp_path, "upload", FAKE_AWS_FAIL="s3 cp")
    assert result.returncode != 0
    assert "backups/2026-01-01.dump" in bucket_keys(tmp_path)


# ---------------------------------------------------------------- fetch


def test_fetch_takes_the_newest_complete_backup(tmp_path: Path) -> None:
    put_backup(tmp_path, "2026-12-12")
    put_backup(tmp_path, "2026-12-13", users=9)
    put(tmp_path, "backups/2026-12-14.dump")  # no sidecar: an unfinished upload
    result = run(tmp_path, "fetch")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((tmp_path / "backup.json").read_text())["counts"]["users"] == 9
    assert (tmp_path / "backup.dump").read_bytes() == b"PGDMP 2026-12-13"


def test_fetch_rejects_a_dump_that_does_not_match_its_sha256(tmp_path: Path) -> None:
    put_backup(tmp_path, "2026-12-13")
    put(tmp_path, "backups/2026-12-13.dump", b"tampered")
    result = run(tmp_path, "fetch")
    assert result.returncode != 0
    assert "sha256" in result.stderr


def test_fetch_with_no_backup_fails(tmp_path: Path) -> None:
    result = run(tmp_path, "fetch")
    assert result.returncode != 0
    assert "no complete backup" in result.stderr


# ---------------------------------------------------------------- restore


def fetched(tmp_path: Path, users: int = 3, nodes: int = 5) -> None:
    put_backup(tmp_path, "2026-12-13", users=users, nodes=nodes)
    assert run(tmp_path, "fetch").returncode == 0


def test_restore_goes_to_the_branch_host_and_compares_counts(tmp_path: Path) -> None:
    fetched(tmp_path, users=3, nodes=5)
    result = run(tmp_path, "restore", BRANCH, FAKE_RESTORED="3 5")
    assert result.returncode == 0, result.stdout + result.stderr
    (restore_call,) = calls(tmp_path, "pg_restore")
    args = restore_call["args"]
    for flag in ("--clean", "--if-exists", "--single-transaction", "--exit-on-error"):
        assert flag in args
    target = f"postgresql://dbx_migrator:{PASSWORD}@{BRANCH_HOST}/neondb?sslmode=require"
    assert f"--dbname={target}" in args
    assert all(PROD_HOST not in a for a in args)
    (count_call,) = [c for c in calls(tmp_path, "psql") if "sql" in c]
    assert f"--dbname={target}" in count_call["args"]
    assert f"::add-mask::{target}" in result.stdout
    assert "restore rehearsal passed" in result.stdout
    assert_no_secret(result)


def test_restore_fails_when_row_counts_differ(tmp_path: Path) -> None:
    fetched(tmp_path, users=3, nodes=5)
    result = run(tmp_path, "restore", BRANCH, FAKE_RESTORED="3 4")
    assert result.returncode != 0
    assert "row counts differ" in result.stderr


def test_a_failed_pg_restore_fails(tmp_path: Path) -> None:
    fetched(tmp_path)
    result = run(tmp_path, "restore", BRANCH, FAKE_RESTORE_EXIT="1")
    assert result.returncode != 0
    assert "pg_restore" in result.stderr


@pytest.mark.parametrize(
    "responses",
    [
        neon(name="main"),
        neon(name="ci/x", default=True),
        neon(name="ci/x", protected=True),
        neon(host=PROD_HOST),
        neon(host="ep-restore-2-pooler.eu-central-1.aws.neon.tech"),
        neon(host="evil host; rm -rf /"),
        {},
    ],
)
def test_restore_never_targets_anything_but_a_temporary_branch(
    tmp_path: Path, responses: dict[str, Any]
) -> None:
    fetched(tmp_path)
    result = run(tmp_path, "restore", BRANCH, responses=responses)
    assert result.returncode != 0
    assert calls(tmp_path, "pg_restore") == []
    assert_no_secret(result)


@pytest.mark.parametrize("branch", ["main", "br-x; rm -rf /", ""])
def test_restore_rejects_a_malformed_branch_id(tmp_path: Path, branch: str) -> None:
    fetched(tmp_path)
    result = run(tmp_path, "restore", branch)
    assert result.returncode != 0
    assert calls(tmp_path, "curl") == []


def test_restore_without_a_fetched_backup_fails(tmp_path: Path) -> None:
    result = run(tmp_path, "restore", BRANCH)
    assert result.returncode != 0
    assert calls(tmp_path, "pg_restore") == []


def test_install_client_rejects_a_bad_version(tmp_path: Path) -> None:
    result = run(tmp_path, "install-client", "18; echo hi")
    assert result.returncode != 0


def test_unknown_phase_is_rejected(tmp_path: Path) -> None:
    assert run(tmp_path, "deploy").returncode == 2


# ---------------------------------------------------------------- workflow


def load() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def test_workflow_runs_daily_and_on_demand_with_a_rehearsal_input() -> None:
    workflow = load()
    # PyYAML reads the bare key `on` as the boolean True.
    on = workflow["on"] if "on" in workflow else workflow[True]
    assert on["schedule"] == [{"cron": "17 3 * * *"}]
    rehearsal = on["workflow_dispatch"]["inputs"]["restore-rehearsal"]
    assert rehearsal["type"] == "boolean"
    assert rehearsal["default"] is False


def test_jobs_use_only_the_production_environment_from_main() -> None:
    jobs = load()["jobs"]
    assert set(jobs) == {"backup", "restore-rehearsal"}
    for job in jobs.values():
        assert job["environment"] == "production"
        assert "github.ref == 'refs/heads/main'" in job["if"]
    assert jobs["restore-rehearsal"]["needs"] == "backup"
    assert "inputs.restore-rehearsal" in jobs["restore-rehearsal"]["if"]
    assert "vars.AGENTS_PAUSED != 'true'" in jobs["restore-rehearsal"]["if"]


def test_secrets_live_only_in_the_steps_that_need_them() -> None:
    workflow = load()
    assert "secrets." not in json.dumps(workflow.get("env", {}))
    allowed = {
        "DATABASE_URL_MIGRATIONS",
        "BACKUP_R2_ACCESS_KEY_ID",
        "BACKUP_R2_SECRET_ACCESS_KEY",
        "NEON_API_KEY",
    }
    for job in workflow["jobs"].values():
        assert "secrets." not in json.dumps(job.get("env", {}))
        for step in job["steps"]:
            for name, value in step.get("env", {}).items():
                if "secrets." in str(value):
                    assert name in allowed
                    assert value == f"${{{{ secrets.{name} }}}}"
            assert "secrets." not in step.get("run", "")


def test_rehearsal_always_deletes_its_branch() -> None:
    steps = load()["jobs"]["restore-rehearsal"]["steps"]
    delete = next(s for s in steps if "neon-ci-branch.sh delete" in s.get("run", ""))
    assert delete["if"] == "always()"
    create = next(s for s in steps if "neon-ci-branch.sh create" in s.get("run", ""))
    assert create["env"]["NEON_SEED_BRANCH"] == "main"


def test_actions_are_pinned_to_a_commit() -> None:
    for job in load()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                ref = step["uses"].split("@", 1)[1]
                assert len(ref) == 40
                assert all(c in "0123456789abcdef" for c in ref)
