"""Acceptance tests for DRO-25 (daily database backup to R2 and a rehearsed restore).

Written by QA from the "Done when" criteria of DRO-25, not from the implementation (ADR-010).
Real production, R2 and Neon are out of reach, so the script runs end to end against a small
simulated world, independent of the fakes in test_backup.py:

- "production" is a database whose live row counts change while the backup runs, so a test can
  tell the counts at dump time apart from the counts a moment later;
- pg_dump writes the rows it sees (the snapshot it was given, else the live rows) into the dump;
- pg_restore loads a dump into whatever host it targets, and psql counts rows on that host;
- R2 is a directory that also holds user file bytes outside `backups/`;
- the Neon API answers for one temporary `ci/` branch.

Criteria that need a real run after merge (the first scheduled backup, the one-off rehearsal
against real Neon) are "verified after merge": here the mechanism is proven with the fakes.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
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
NEON_SCRIPT = ROOT / ".github" / "scripts" / "neon-ci-branch.sh"
RUNBOOK = ROOT / "docs" / "runbooks" / "restore.md"
BASH = shutil.which("bash") or "/bin/bash"

PROD_HOST = "ep-prod-a1.eu-central-1.aws.neon.tech"
BRANCH_HOST = "ep-rehearse-b2.eu-central-1.aws.neon.tech"
BRANCH_ID = "br-rehearse-42"
PASSWORD_RAW = "p@ss/w0rd"  # noqa: S105 - fake
PASSWORD_ENC = "p%40ss%2Fw0rd"  # noqa: S105 - fake, URL-encoded form of PASSWORD_RAW
PROD_URL = f"postgresql://dbx_migrator:{PASSWORD_ENC}@{PROD_HOST}/neondb?sslmode=require"
R2_KEY_ID = "qa-fake-r2-key-id"
R2_SECRET = "qa-fake-r2-secret-0123456789"  # noqa: S105 - fake
NEON_KEY = "qa-fake-neon-api-key-abcdef"
SECRETS = (PASSWORD_ENC, PASSWORD_RAW, PROD_URL, R2_SECRET, NEON_KEY)

# ---------------------------------------------------------------- simulated world

COMMON = r"""
import json, os, re, sys
from pathlib import Path
WORLD = Path(os.environ["QA_WORLD"])
def log(tool, **extra):
    entry = {"tool": tool, "args": sys.argv[1:], **extra}
    with open(WORLD / "calls.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")
def host_of(url):
    rest = url.split("://", 1)[1]
    rest = rest.rsplit("@", 1)[-1]
    return re.split(r"[/?:]", rest, 1)[0]
def dbname(args):
    for i, a in enumerate(args):
        if a.startswith("--dbname="):
            return a.split("=", 1)[1]
        if a in ("-d", "--dbname"):
            return args[i + 1]
    return None
def db(host):
    path = WORLD / "db" / (host + ".json")
    return json.loads(path.read_text()) if path.exists() else None
def save_db(host, rows):
    (WORLD / "db").mkdir(exist_ok=True)
    (WORLD / "db" / (host + ".json")).write_text(json.dumps(rows))
"""

FAKE_PSQL = (
    f"#!{sys.executable}\n"
    + COMMON
    + r"""
import subprocess
args = sys.argv[1:]
url = dbname(args)
host = host_of(url)
rows = db(host)
if rows is None:
    print(f"psql: error: could not connect to {host}", file=sys.stderr); sys.exit(2)
if "-c" in args:
    sql = args[args.index("-c") + 1]
    log("psql", host=host, sql=sql)
    vals = []
    for m in re.finditer(r"count\(\*\)\s+FROM\s+(\w+)", sql, re.I):
        vals.append(str(rows[m.group(1)]))
    print((" " if "||" in sql else "|").join(vals)); sys.exit(0)
script = sys.stdin.read()
log("psql", host=host, script=script)
# A session: values selected with \gset come from the state at the start of the transaction.
snapshot_rows = dict(rows)
snap_id = "00000007-0000002A-1"
values = {}
for m in re.finditer(r"(.+?)\s+AS\s+(\w+)\s*[,\n]", script + "\n", re.I):
    expr, name = m.group(1), m.group(2)
    c = re.search(r"count\(\*\)\s+FROM\s+(\w+)", expr, re.I)
    if "pg_export_snapshot" in expr:
        values[name] = snap_id
        (WORLD / "snapshot.json").write_text(json.dumps({"id": snap_id, "rows": snapshot_rows}))
    elif c:
        values[name] = str(snapshot_rows[c.group(1)])
    elif "server_version_num" in expr:
        values[name] = str(rows["_major"])
    elif "server_version" in expr:
        values[name] = f"{rows['_major']}.2"
# Production keeps taking writes while the backup session is open.
live = dict(rows)
live["users"] += 7
live["nodes"] += 11
save_db(host, live)
env = dict(os.environ)
for line in script.splitlines():
    line = line.strip()
    if line.startswith("\\setenv "):
        _, name, ref = line.split(None, 2)
        env[name] = values.get(ref.lstrip(":"), ref)
    elif line.startswith("\\! "):
        r = subprocess.run(["sh", "-c", line[3:]], env=env, check=False)
(WORLD / "snapshot.json").unlink(missing_ok=True)
"""
)

FAKE_PG_DUMP = (
    f"#!{sys.executable}\n"
    + COMMON
    + r"""
args = sys.argv[1:]
if args == ["--version"]:
    print("pg_dump (PostgreSQL) " + os.environ.get("QA_CLIENT_MAJOR", "18") + ".1"); sys.exit(0)
url = dbname(args)
host = host_of(url)
fmt = [a for a in args if a.startswith("--format=") or a.startswith("-F")]
snap = [a.split("=", 1)[1] for a in args if a.startswith("--snapshot=")]
log("pg_dump", host=host)
rows = db(host)
if snap:
    s = json.loads((WORLD / "snapshot.json").read_text())
    assert s["id"] == snap[0]
    rows = s["rows"]
out = [a.split("=", 1)[1] for a in args if a.startswith("--file=")]
if not out and "-f" in args:
    out = [args[args.index("-f") + 1]]
custom = any(a in ("--format=custom", "--format=c", "-Fc") for a in fmt)
body = ("PGDMP" if custom else "-- plain SQL") + "\n" + json.dumps(
    {"users": rows["users"], "nodes": rows["nodes"]})
if out:
    Path(out[0]).write_text(body)
else:
    sys.stdout.write(body)
"""
)

FAKE_PG_RESTORE = (
    f"#!{sys.executable}\n"
    + COMMON
    + r"""
args = sys.argv[1:]
url = dbname(args)
host = host_of(url)
dump = Path(args[-1]).read_text()
log("pg_restore", host=host)
assert dump.startswith("PGDMP"), "pg_restore needs a custom-format dump"
rows = json.loads(dump.split("\n", 1)[1])
if host == os.environ["QA_PROD_HOST"]:
    (WORLD / "RESTORED_INTO_PRODUCTION").write_text("yes")
existing = db(host) or {"_major": 18}
if "--clean" not in args and existing.get("users"):
    rows = {k: rows[k] + existing[k] for k in ("users", "nodes")}  # rows appended, not replaced
save_db(host, {**existing, **rows})
"""
)

FAKE_AWS = (
    f"#!{sys.executable}\n"
    + COMMON
    + r"""
import shutil
args = sys.argv[1:]
log("aws", env_key=os.environ.get("AWS_ACCESS_KEY_ID"),
    env_secret_set=bool(os.environ.get("AWS_SECRET_ACCESS_KEY")))
while args and args[0].startswith("--"):
    args = args[2:]
r2 = WORLD / "r2"
def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default
def path(bucket, key):
    assert bucket == "dbx-prod", bucket
    return r2 / key
def s3url(u):
    b, _, k = u[len("s3://"):].partition("/")
    return path(b, k)
def keys(prefix=""):
    return sorted(str(p.relative_to(r2)) for p in r2.rglob("*")
                  if p.is_file() and str(p.relative_to(r2)).startswith(prefix))
cmd = args[:2]
if cmd == ["s3", "cp"]:
    src, dst = args[2], args[3]
    if dst.startswith("s3://"):
        t = s3url(dst); t.parent.mkdir(parents=True, exist_ok=True); shutil.copy(src, t)
    else:
        shutil.copy(s3url(src), dst)
elif cmd == ["s3", "rm"]:
    s3url(args[2]).unlink()
elif cmd == ["s3", "ls"]:
    u = args[2]; b, _, pre = u[len("s3://"):].partition("/")
    for k in keys(pre):
        cut = len(pre.rsplit("/", 1)[0]) + 1 if "/" in pre else 0
        print(f"2026-01-01 00:00:00 {(r2 / k).stat().st_size} {k[cut:]}")
elif cmd == ["s3api", "list-objects-v2"]:
    ks = keys(opt("--prefix", ""))
    print(json.dumps({"Contents": [{"Key": k, "Size": (r2 / k).stat().st_size} for k in ks]}
                     if ks else {"KeyCount": 0}))
elif cmd == ["s3api", "head-object"]:
    print(json.dumps({"ContentLength": path(opt("--bucket"), opt("--key")).stat().st_size}))
elif cmd == ["s3api", "delete-object"]:
    path(opt("--bucket"), opt("--key")).unlink()
elif cmd == ["s3api", "get-object"]:
    shutil.copy(path(opt("--bucket"), opt("--key")), args[-1]); print("{}")
elif cmd == ["s3api", "put-object"]:
    t = path(opt("--bucket"), opt("--key")); t.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(opt("--body"), t); print("{}")
else:
    print("unsupported fake aws call: " + " ".join(cmd), file=sys.stderr); sys.exit(9)
"""
)

FAKE_CURL = (
    f"#!{sys.executable}\n"
    + COMMON
    + r"""
import urllib.parse
args = sys.argv[1:]
url = [a for a in args if a.startswith("http")][0]
log("curl", url=url)
p = urllib.parse.urlparse(url).path
api = json.loads((WORLD / "neon.json").read_text())
status, body = 404, {"message": "not found"}
for suffix, answer in api.items():
    if p.endswith(suffix):
        status, body = answer
out = args[args.index("-o") + 1] if "-o" in args else None
if out:
    Path(out).write_text(json.dumps(body))
else:
    sys.stdout.write(json.dumps(body))
if "-w" in args:
    sys.stdout.write(str(status))
"""
)

FAKES = {
    "psql": FAKE_PSQL,
    "pg_dump": FAKE_PG_DUMP,
    "pg_restore": FAKE_PG_RESTORE,
    "aws": FAKE_AWS,
    "curl": FAKE_CURL,
}


class World:
    """One simulated production + R2 + Neon, shared by the phases of one test."""

    def __init__(self, root: Path, users: int = 12, nodes: int = 34) -> None:
        self.root = root
        self.bin = root / "bin"
        self.tmp = root / "runner-temp"
        for d in (self.bin, self.tmp, root / "r2", root / "db"):
            d.mkdir(parents=True, exist_ok=True)
        for name, body in FAKES.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.set_db(PROD_HOST, users, nodes)
        # A fresh Neon branch of `main` starts as a copy of production.
        self.set_db(BRANCH_HOST, users + 100, nodes + 100)
        self.neon(name=f"ci/restore-{BRANCH_ID}")
        self.outputs: list[str] = []

    def set_db(self, host: str, users: int, nodes: int, major: int = 18) -> None:
        (self.root / "db" / f"{host}.json").write_text(
            json.dumps({"users": users, "nodes": nodes, "_major": major})
        )

    def rows(self, host: str) -> dict[str, int]:
        data = json.loads((self.root / "db" / f"{host}.json").read_text())
        return {"users": data["users"], "nodes": data["nodes"]}

    def neon(self, name: str, host: str = BRANCH_HOST, **flags: Any) -> None:
        api = {
            f"/branches/{BRANCH_ID}": [200, {"branch": {"id": BRANCH_ID, "name": name, **flags}}],
            f"/branches/{BRANCH_ID}/endpoints": [
                200,
                {"endpoints": [{"id": "ep-1", "type": "read_write", "host": host}]},
            ],
        }
        (self.root / "neon.json").write_text(json.dumps(api))

    def r2_keys(self) -> set[str]:
        r2 = self.root / "r2"
        return {str(p.relative_to(r2)) for p in r2.rglob("*") if p.is_file()}

    def put_r2(self, key: str, data: str = "bytes") -> None:
        p = self.root / "r2" / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)

    def calls(self, tool: str) -> list[dict[str, Any]]:
        f = self.root / "calls.jsonl"
        if not f.exists():
            return []
        return [c for c in map(json.loads, f.read_text().splitlines()) if c["tool"] == tool]

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        """One workflow step: only the secrets that step declares are in its environment."""
        base = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.root),
            "QA_WORLD": str(self.root),
            "QA_PROD_HOST": PROD_HOST,
            "RUNNER_TEMP": str(self.tmp),
            "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"),
            "R2_ENDPOINT": "https://acct.r2.cloudflarestorage.com",
            "BACKUP_BUCKET": "dbx-prod",
            "BACKUP_PREFIX": "backups/",
            "BACKUP_KEEP_DAYS": "14",
            "NEON_PROJECT_ID": "qa-project-1",
        }
        base.update(env)
        result = subprocess.run(  # noqa: S603 - fixed script, test-controlled args
            [BASH, str(SCRIPT), *args],
            env=base,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.outputs.append(result.stdout + result.stderr)
        return result

    def dump(self) -> subprocess.CompletedProcess[str]:
        return self.run("dump", DATABASE_URL_MIGRATIONS=PROD_URL)

    def upload(self) -> subprocess.CompletedProcess[str]:
        return self.run(
            "upload", BACKUP_R2_ACCESS_KEY_ID=R2_KEY_ID, BACKUP_R2_SECRET_ACCESS_KEY=R2_SECRET
        )

    def fetch(self) -> subprocess.CompletedProcess[str]:
        return self.run(
            "fetch", BACKUP_R2_ACCESS_KEY_ID=R2_KEY_ID, BACKUP_R2_SECRET_ACCESS_KEY=R2_SECRET
        )

    def restore(self, branch: str = BRANCH_ID) -> subprocess.CompletedProcess[str]:
        return self.run("restore", branch, NEON_API_KEY=NEON_KEY, DATABASE_URL_MIGRATIONS=PROD_URL)


def ok(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stdout + result.stderr


def today() -> str:
    return dt.datetime.now(dt.UTC).date().isoformat()


def days_ago(n: int) -> str:
    return (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=n)).isoformat()


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def backed_up(world: World) -> None:
    ok(world.dump())
    ok(world.upload())


# ================================================================ AC1: daily dump to R2


def load_workflow() -> dict[Any, Any]:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert isinstance(data, dict)
    return data


def triggers() -> dict[str, Any]:
    wf = load_workflow()
    on = wf.get("on", wf.get(True))  # PyYAML reads the key `on` as True
    assert isinstance(on, dict)
    return on


def test_ac1_workflow_is_scheduled_daily() -> None:
    """Given the backup workflow, then it has a schedule that fires once every day."""
    schedules = triggers().get("schedule") or []
    assert schedules, "no schedule trigger"
    daily = []
    for entry in schedules:
        minute, hour, dom, month, dow = entry["cron"].split()
        if minute.isdigit() and hour.isdigit() and (dom, month, dow) == ("*", "*", "*"):
            daily.append(entry["cron"])
    assert len(daily) == 1, schedules


def test_ac1_scheduled_job_dumps_then_uploads() -> None:
    """The job that runs on schedule dumps and uploads, in that order, on every run."""
    jobs = load_workflow()["jobs"]
    always = [j for j in jobs.values() if "inputs." not in str(j.get("if", ""))]
    assert always, "no job runs on the schedule"
    runs = [s.get("run", "") for j in always for s in j["steps"]]
    dump = next(i for i, r in enumerate(runs) if re.search(r"backup\.sh\s+dump\b", r))
    upload = next(i for i, r in enumerate(runs) if re.search(r"backup\.sh\s+upload\b", r))
    assert dump < upload


def test_ac1_dump_uses_pg_dump_custom_format_against_production(world: World) -> None:
    """When the backup runs, pg_dump --format=custom reads the production database."""
    ok(world.dump())
    dumps = world.calls("pg_dump")
    dumps = [c for c in dumps if c["args"] != ["--version"]]
    assert len(dumps) == 1
    assert dumps[0]["host"] == PROD_HOST
    assert any(a in ("--format=custom", "-Fc", "--format=c") for a in dumps[0]["args"])


def test_ac1_dump_is_uploaded_to_r2_under_backups_today(world: World) -> None:
    """Then R2 holds backups/<today UTC>.dump, byte for byte what pg_dump wrote."""
    backed_up(world)
    key = f"backups/{today()}.dump"
    assert key in world.r2_keys()
    content = (world.root / "r2" / key).read_text()
    assert content.startswith("PGDMP")
    # The dump in R2 is the production data seen by the backup, not something else.
    assert json.loads(content.split("\n", 1)[1]) == {"users": 12, "nodes": 34}


def test_ac1_dumps_older_than_14_days_are_deleted(world: World) -> None:
    """Given daily backups going back 30 days, when today's backup runs, then the ones older
    than 14 days are gone and the recent ones stay."""
    for n in range(1, 31):
        world.put_r2(f"backups/{days_ago(n)}.dump", "PGDMP\n{}")
        world.put_r2(f"backups/{days_ago(n)}.json", "{}")
    backed_up(world)
    keys = world.r2_keys()
    dumps = {k for k in keys if k.endswith(".dump")}
    for n in range(15, 31):
        assert f"backups/{days_ago(n)}.dump" not in dumps, f"{n} days old was kept"
    for n in range(14):
        assert f"backups/{days_ago(n)}.dump" in dumps, f"{n} days old was deleted"
    # The boundary day (exactly 14 days) may go either way; at most 15 dumps remain.
    assert 14 <= len(dumps) <= 15


def test_ac1_retention_never_touches_user_files_in_the_same_bucket(world: World) -> None:
    """R2 bucket dbx-prod also stores user files: pruning old dumps must leave them alone,
    even when they are old or look like a dump."""
    user_files = {
        "users/1/2020-01-01.dump",
        "files/abc/2019-05-05.json",
        "2020-01-01.dump",
        "backups-old/2020-01-01.dump",
    }
    for key in user_files:
        world.put_r2(key)
    world.put_r2(f"backups/{days_ago(40)}.dump", "PGDMP\n{}")
    backed_up(world)
    assert user_files <= world.r2_keys()
    assert f"backups/{days_ago(40)}.dump" not in world.r2_keys()


def test_ac1_a_failed_dump_deletes_no_existing_backup(world: World) -> None:
    """If production cannot be dumped, the old backups are the only way back: keep them."""
    for n in range(1, 31):
        world.put_r2(f"backups/{days_ago(n)}.dump", "PGDMP\n{}")
        world.put_r2(f"backups/{days_ago(n)}.json", "{}")
    before = world.r2_keys()
    (world.root / "db" / f"{PROD_HOST}.json").unlink()  # production unreachable
    dumped = world.dump()
    assert dumped.returncode != 0
    world.upload()  # the workflow would not run it, but even if it did
    assert world.r2_keys() == before


# ================================================================ AC2: restore rehearsal


def test_ac2_rehearsal_is_a_manual_option_of_the_workflow() -> None:
    """The rehearsal runs from the workflow (cloud sandboxes cannot reach R2), behind the
    workflow_dispatch input `restore-rehearsal`."""
    dispatch = triggers().get("workflow_dispatch") or {}
    assert "restore-rehearsal" in (dispatch.get("inputs") or {})


def test_ac2_rehearsal_job_creates_restores_into_and_always_deletes_a_fresh_branch() -> None:
    jobs = load_workflow()["jobs"]
    rehearsal = [j for j in jobs.values() if "restore-rehearsal" in str(j.get("if", ""))]
    assert len(rehearsal) == 1
    job = rehearsal[0]
    steps = job["steps"]
    runs = [s.get("run", "") for s in steps]
    create = next(i for i, r in enumerate(runs) if re.search(r"neon-ci-branch\.sh\s+create", r))
    fetch = next(i for i, r in enumerate(runs) if re.search(r"backup\.sh\s+fetch\b", r))
    restore = next(i for i, r in enumerate(runs) if re.search(r"backup\.sh\s+restore\b", r))
    delete = next(i for i, r in enumerate(runs) if re.search(r"neon-ci-branch\.sh\s+delete", r))
    assert create < restore < delete and fetch < restore
    assert "always()" in str(steps[delete].get("if", "")), "branch is not deleted on failure"
    # The branch is fresh (created in this run) and is the one restored into.
    branch_name = str(job.get("env", {}).get("NEON_BRANCH_NAME", "")) + runs[create]
    assert "ci/" in branch_name
    step_id = steps[create].get("id")
    assert step_id
    restore_text = json.dumps(steps[restore])
    assert f"steps.{step_id}.outputs.branch_id" in restore_text
    # neon-ci-branch.sh publishes exactly that output name.
    assert "branch_id=" in NEON_SCRIPT.read_text()
    # The latest dump is today's: the rehearsal waits for the backup job.
    assert job.get("needs") in ("backup", ["backup"]) or "backup" in (job.get("needs") or [])


def test_ac2_restore_rehearsal_end_to_end_counts_match_production_at_dump_time(
    world: World,
) -> None:
    """Given production with 12 users and 34 nodes when the dump starts, and writes landing
    while it runs, when the latest dump is restored into a fresh Neon branch, then the branch
    has 12 users and 34 nodes, the counts the dump recorded, and the rehearsal passes."""
    world.put_r2(f"backups/{days_ago(3)}.dump", "PGDMP\n" + json.dumps({"users": 1, "nodes": 1}))
    world.put_r2(f"backups/{days_ago(3)}.json", json.dumps({"counts": {"users": 1, "nodes": 1}}))
    backed_up(world)
    assert world.rows(PROD_HOST) != {"users": 12, "nodes": 34}, "fake: production must move"
    ok(world.fetch())
    result = world.restore()
    ok(result)
    assert world.rows(BRANCH_HOST) == {"users": 12, "nodes": 34}
    assert not (world.root / "RESTORED_INTO_PRODUCTION").exists()
    summary = (world.root / "summary.md").read_text()
    assert "users=12" in summary and "nodes=34" in summary


def test_ac2_rehearsal_fails_when_restored_counts_do_not_match(world: World) -> None:
    """If the restored branch does not have the production counts, the rehearsal is red."""
    backed_up(world)
    ok(world.fetch())
    # Corrupt the fetched dump's content but keep it a valid custom dump (as if rows were lost).
    for p in world.tmp.iterdir():
        if p.read_text().startswith("PGDMP"):
            p.write_text("PGDMP\n" + json.dumps({"users": 12, "nodes": 30}))
    result = world.restore()
    assert result.returncode != 0


def test_ac2_rehearsal_restores_the_latest_backup(world: World) -> None:
    """Given several backups in R2, the rehearsal restores the newest one."""
    for n, users in ((5, 1), (2, 2), (9, 3)):
        world.put_r2(
            f"backups/{days_ago(n)}.dump", "PGDMP\n" + json.dumps({"users": users, "nodes": 0})
        )
    world.set_db(PROD_HOST, 99, 98)
    backed_up(world)
    # Other jobs may run in a fresh runner: forget local files, as the workflow does.
    shutil.rmtree(world.tmp)
    world.tmp.mkdir()
    ok(world.fetch())
    ok(world.restore())
    assert world.rows(BRANCH_HOST) == {"users": 99, "nodes": 98}


@pytest.mark.parametrize(
    ("name", "host", "flags"),
    [
        ("main", BRANCH_HOST, {"default": True}),
        ("production", BRANCH_HOST, {}),
        (f"ci/restore-{BRANCH_ID}", PROD_HOST, {}),
        (f"ci/restore-{BRANCH_ID}", BRANCH_HOST, {"protected": True}),
    ],
)
def test_ac2_rehearsal_never_restores_into_production(
    world: World, name: str, host: str, flags: dict[str, Any]
) -> None:
    """The restore goes into a fresh temporary branch only, never into production."""
    backed_up(world)
    ok(world.fetch())
    before = world.rows(PROD_HOST)
    world.neon(name=name, host=host, **flags)
    result = world.restore()
    assert result.returncode != 0
    assert not (world.root / "RESTORED_INTO_PRODUCTION").exists()
    assert world.rows(PROD_HOST) == before


def test_ac2_runbook_documents_the_restore_steps() -> None:
    """The steps are written down in docs/runbooks/restore.md."""
    assert RUNBOOK.exists()
    text = RUNBOOK.read_text()
    for needle in ("pg_restore", "backups/", "restore-rehearsal", "users", "nodes", "branch"):
        assert needle in text, needle
    # Numbered, runnable steps, not prose only.
    assert len(re.findall(r"^\s*\d+\.\s", text, re.MULTILINE)) >= 5


# ================================================================ AC3: production secrets only


def test_ac3_every_job_that_uses_secrets_runs_in_the_production_environment() -> None:
    wf = load_workflow()
    assert "secrets." not in json.dumps(wf.get("env", {})), "secrets in workflow-level env"
    for name, job in wf["jobs"].items():
        text = json.dumps(job)
        env = job.get("environment")
        env_name = env.get("name") if isinstance(env, dict) else env
        if "secrets." in text:
            assert env_name == "production", name
        assert env_name in (None, "production"), name
    assert "secrets: inherit" not in WORKFLOW.read_text()


def test_ac3_workflow_never_echoes_or_exports_secrets() -> None:
    wf = load_workflow()
    for job in wf["jobs"].values():
        for step in job["steps"]:
            run = step.get("run", "")
            assert "secrets." not in run, "secret interpolated into a shell command"
            assert "set -x" not in run and "ACTIONS_STEP_DEBUG" not in run
            uses = step.get("uses", "")
            assert "upload-artifact" not in uses, "the dump must not become a build artifact"


def assert_nothing_secret_printed(world: World) -> None:
    for out in world.outputs:
        for line in out.splitlines():
            if line.startswith("::add-mask::"):
                continue  # GitHub consumes these lines and hides the value from then on
            for secret in SECRETS:
                assert secret not in line, f"secret printed in a log line: {line!r}"
    summary = world.root / "summary.md"
    if summary.exists():
        text = summary.read_text()  # the job summary is not masked by GitHub
        for secret in SECRETS:
            assert secret not in text


def test_ac3_full_backup_and_rehearsal_print_no_secret(world: World) -> None:
    backed_up(world)
    ok(world.fetch())
    ok(world.restore())
    assert_nothing_secret_printed(world)


def test_ac3_failures_print_no_secret(world: World) -> None:
    """Error paths are where URLs leak most often."""
    world.set_db(PROD_HOST, 1, 1, major=19)  # server newer than pg_dump
    world.dump()
    (world.root / "db" / f"{PROD_HOST}.json").unlink()
    world.dump()
    world.upload()
    world.fetch()
    world.neon(name="main", default=True)
    world.restore()
    assert_nothing_secret_printed(world)


def test_ac3_percent_decoded_password_is_masked_before_use(world: World) -> None:
    """GitHub masks the secret as stored (URL-encoded); the decoded password must be masked too,
    or an error message quoting it would show it."""
    ok(world.dump())
    out = world.outputs[-1]
    assert f"::add-mask::{PASSWORD_RAW}" in out
    assert f"::add-mask::{PASSWORD_ENC}" in out or f"::add-mask::{PROD_URL}" in out


def test_ac3_r2_credentials_are_the_backup_token(world: World) -> None:
    """R2 calls use the backup token from the production environment."""
    backed_up(world)
    for call in world.calls("aws"):
        assert call["env_key"] == R2_KEY_ID
        assert call["env_secret_set"]
