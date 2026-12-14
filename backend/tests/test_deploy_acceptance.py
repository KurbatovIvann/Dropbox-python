"""Acceptance tests for the production deploy (DRO-20 "Done when"), written by QA from the spec.

The workflow phases of .github/scripts/deploy.sh run in order (build -> migrate -> release),
stopping at the first failing phase as GitHub Actions does, with fake `vercel`, `curl`, `gh`
and `make` first on PATH. Every fake appends one line per call to a shared ordered log, so a
test can assert what ran and in which order. The fake `gh` keeps an in-memory GitHub
Deployments API in a JSON file and honours the `task` and `environment` query filters.
Nothing reaches Vercel, GitHub or a database; live verification is the first deploy on main.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "deploy.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"
BASH = shutil.which("bash") or "/bin/bash"

DOMAIN = "dropbox-python.vercel.app"
STAGED_HOST = "dbx-staged-qa.vercel.app"
NEW_DPL = "dpl_QaNew"
OLD_DPL = "dpl_QaServingBefore"
GOOD_DPL = "dpl_QaLastGood"

VERCEL_TOKEN = "qa-vercel-token-0b1e"  # noqa: S105 - fake value
BYPASS = "qa-bypass-secret-7c2d"
GH_TOKEN = "qa-gh-token-4f9a"  # noqa: S105 - fake value
DB_PASSWORD = "qa-db-password-91ab"  # noqa: S105 - fake value
DB_URL = f"postgresql://dbx_migrator:{DB_PASSWORD}@ep-qa.eu-central-1.aws.neon.tech/neondb"
SECRETS = (VERCEL_TOKEN, BYPASS, GH_TOKEN, DB_PASSWORD)

PHASES = ("build", "migrate", "release")

_COMMON = """
import json, os, sys
STATE = os.environ["STATE"]
def log(line):
    with open(os.path.join(STATE, "log"), "a") as f:
        f.write(line + "\\n")
def serving():
    with open(os.path.join(STATE, "serving")) as f:
        return f.read().strip()
"""

FAKE_VERCEL = (
    _COMMON
    + """
args = sys.argv[1:]
if args[:1] == ["--token"]:
    if args[1] != os.environ.get("VERCEL_TOKEN"):
        sys.exit(9)
    args = args[2:]
log("vercel " + " ".join(args))
cmd = args[0]
if cmd == "pull":
    sys.exit(0)
if cmd == "build":
    print("preview-migrate: skipped (VERCEL_ENV=%s; only preview builds migrate)"
          % os.environ.get("VERCEL_ENV", "unset"))
    os.makedirs(".vercel/output/static", exist_ok=True)
    os.makedirs(".vercel/output/functions/index.func", exist_ok=True)
    with open(".vercel/output/static/index.html", "w") as f:
        f.write('<div id="root"></div>')
    with open(".vercel/output/functions/index.func/.vc-config.json", "w") as f:
        json.dump({"runtime": "python3.13"}, f)
    sys.exit(int(os.environ.get("QA_BUILD_RC", "0")))
if cmd == "deploy":
    print("Inspect: https://vercel.com/x/y", file=sys.stderr)
    print("https://" + os.environ["QA_STAGED_HOST"])
    sys.exit(0)
if cmd == "curl":
    path = args[1]
    if path == "/api/v1/healthz":
        if os.environ.get("QA_STAGED_DOWN"):
            sys.exit(22)
        print('{"status":"ok"}')
    else:
        print('{"status":"ready"}')
    sys.exit(0)
if cmd == "promote":
    with open(os.path.join(STATE, "serving"), "w") as f:
        f.write(args[1])
    sys.exit(0)
# `vercel rollback` and anything else: record it (already logged) and succeed, so a test
# can see it was called.
sys.exit(0)
"""
)

FAKE_CURL = (
    _COMMON
    + """
args = sys.argv[1:]
url = args[-1]
headers = [args[i + 1] for i, a in enumerate(args) if a == "-H"]
bypass = any(h.startswith("x-vercel-protection-bypass:") for h in headers)
log("curl " + url + (" [bypass]" if bypass else ""))
staged = "https://" + os.environ["QA_STAGED_HOST"]
api = "https://api.vercel.com/v13/deployments/"
if url.startswith(api + os.environ["QA_STAGED_HOST"] + "?"):
    print(json.dumps({"id": os.environ["QA_NEW_DPL"]}))
elif url.startswith(api + os.environ["QA_DOMAIN"] + "?"):
    print(json.dumps({"id": serving()}))
elif url.startswith(api + "dpl_"):
    # Every dpl_ id is a READY production deployment of this project, as in production.
    dpl = url[len(api):].partition("?")[0]
    print(json.dumps({"id": dpl, "projectId": os.environ["VERCEL_PROJECT_ID"],
                      "target": "production", "readyState": "READY"}))
elif url == staged + "/api/v1/healthz":
    if os.environ.get("QA_STAGED_DOWN"):
        sys.exit(22)
    print('{"status":"ok"}')
elif url == staged + "/api/v1/readyz":
    print('{"status":"ready"}')
elif url == "https://" + os.environ["QA_DOMAIN"] + "/api/v1/healthz":
    if os.environ.get("QA_NEW_BROKEN") and serving() == os.environ["QA_NEW_DPL"]:
        sys.exit(22)
    print('{"status":"ok"}')
elif url == "https://" + os.environ["QA_DOMAIN"] + "/":
    print('<html><div id="root"></div></html>')
else:
    sys.exit(6)
"""
)

FAKE_GH = (
    _COMMON
    + """
import subprocess, urllib.parse
args = sys.argv[1:]
assert args[0] == "api", args
path, rest = args[1], args[2:]
jq = None; fields = {}; body = None; method = None
i = 0
while i < len(rest):
    a = rest[i]
    if a == "--jq":
        jq = rest[i + 1]; i += 2
    elif a == "--input":
        body = sys.stdin.read() if rest[i + 1] == "-" else open(rest[i + 1]).read(); i += 2
    elif a in ("-f", "-F", "--field", "--raw-field"):
        k, v = rest[i + 1].split("=", 1); fields[k] = v; i += 2
    elif a in ("-X", "--method"):
        method = rest[i + 1]; i += 2
    else:
        i += 1
db_path = os.path.join(STATE, "gh.json")
with open(db_path) as f:
    db = json.load(f)
deps = db["deployments"]
route, _, query = path.partition("?")
params = dict(urllib.parse.parse_qsl(query))
parts = route.split("/")  # repos, owner, repo, deployments, [id], [statuses]
assert parts[:4] == ["repos", "owner", "repo", "deployments"], path

def out(obj):
    text = json.dumps(obj)
    if jq:
        text = subprocess.run(["jq", "-r", jq], input=text, capture_output=True,
                              text=True, check=True).stdout
        sys.stdout.write(text)
    else:
        print(text)

def find(dep_id):
    for d in deps:
        if str(d["id"]) == dep_id:
            return d
    sys.exit(4)

if len(parts) == 4 and body is not None:
    req = json.loads(body)
    dep = {"id": db["next_id"], "ref": req.get("ref"), "task": req.get("task", "deploy"),
           "environment": req.get("environment"), "payload": req.get("payload", {}),
           "description": req.get("description"), "statuses": [],
           # GitHub records who created it; the workflow's GITHUB_TOKEN is github-actions[bot].
           "creator": {"login": "github-actions[bot]"}}
    db["next_id"] += 1
    deps.append(dep)
    log("gh create deployment %s %s" % (dep["id"], dep["payload"].get("vercel_deployment_id")))
    out({k: v for k, v in dep.items() if k != "statuses"})
elif len(parts) == 4:
    log("gh list deployments " + query)
    sel = [d for d in deps
           if d["task"] == params.get("task", d["task"])
           and d["environment"] == params.get("environment", d["environment"])]
    sel.sort(key=lambda d: d["id"], reverse=True)
    out([{k: v for k, v in d.items() if k != "statuses"} for d in sel])
elif len(parts) == 5:
    out({k: v for k, v in find(parts[4]).items() if k != "statuses"})
elif len(parts) == 6 and parts[5] == "statuses" and fields:
    dep = find(parts[4])
    dep["statuses"].insert(0, {"state": fields["state"], "description": fields.get("description")})
    log("gh status %s %s" % (dep["id"], fields["state"]))
    out(dep["statuses"][0])
elif len(parts) == 6 and parts[5] == "statuses":
    out(find(parts[4])["statuses"])
else:
    sys.exit(4)
with open(db_path, "w") as f:
    json.dump(db, f)
"""
)

FAKE_MAKE = (
    _COMMON
    + """
url = os.environ.get("DBX_MIGRATIONS_DATABASE_URL", "")
mark = " [migrations-url]" if url == os.environ["QA_DB_URL"] else ""
log("make " + " ".join(sys.argv[1:]) + mark)
sys.exit(int(os.environ.get("QA_MIGRATE_RC", "0")))
"""
)


def _deployment(dep_id: int, dpl: str, states: list[str], **extra: str) -> dict[str, Any]:
    dep: dict[str, Any] = {
        "id": dep_id,
        "ref": "old",
        "task": "deploy:vercel",
        "environment": "production",
        "payload": {"vercel_deployment_id": dpl},
        "statuses": [{"state": s} for s in states],  # newest first, as GitHub returns them
        "creator": {"login": "github-actions[bot]"},
    }
    dep.update(extra)
    return dep


HISTORY = [
    _deployment(5, "dpl_QaOlderGood", ["success", "in_progress"]),
    _deployment(6, GOOD_DPL, ["success", "in_progress"]),
    _deployment(7, "dpl_QaFailedLater", ["failure", "in_progress"]),
    # Newer, successful, but not recorded by this workflow: must never be the rollback target.
    _deployment(8, "dpl_QaOtherTask", ["success"], task="deploy"),
    _deployment(9, "dpl_QaPreview", ["success"], environment="Preview"),
]


class Pipeline:
    def __init__(self, tmp_path: Path, history: list[dict[str, Any]] | None = None) -> None:
        self.tmp = tmp_path
        self.state = tmp_path / "state"
        self.bin = tmp_path / "bin"
        self.work = tmp_path / "work"
        for d in (self.state, self.bin, self.work):
            d.mkdir(parents=True)
        shebang = f"#!{sys.executable} -I\n"
        for name, body in (
            ("vercel", FAKE_VERCEL),
            ("curl", FAKE_CURL),
            ("gh", FAKE_GH),
            ("make", FAKE_MAKE),
        ):
            (self.bin / name).write_text(shebang + body)
            (self.bin / name).chmod(0o755)
        (self.work / ".python-version").write_text("3.13\n")
        (self.state / "serving").write_text(OLD_DPL)
        deps = HISTORY if history is None else history
        self.first_id = max([100, *(int(d["id"]) + 1 for d in deps)])
        db = {"deployments": deps, "next_id": self.first_id}
        (self.state / "gh.json").write_text(json.dumps(db))
        self.summary = tmp_path / "summary.md"
        self.output = ""

    def run(self, **extra: str) -> list[str]:
        """Run the phases like deploy.yml; return the phases that ran (last one failed if any)."""
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "STATE": str(self.state),
            "RUNNER_TEMP": str(self.tmp),
            "GITHUB_STEP_SUMMARY": str(self.summary),
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_SHA": "f" * 40,
            "GITHUB_RUN_ID": "42",
            "VERCEL_ORG_ID": "team_qa",
            "VERCEL_PROJECT_ID": "prj_qa",
            "PROD_DOMAIN": DOMAIN,
            "POLL_SECONDS": "0",
            "PROMOTE_WAIT_TRIES": "3",
            "WATCH_SECONDS": "0",
            "WATCH_INTERVAL": "0",
            "QA_DOMAIN": DOMAIN,
            "QA_STAGED_HOST": STAGED_HOST,
            "QA_NEW_DPL": NEW_DPL,
            "QA_DB_URL": DB_URL,
        }
        # Each workflow step gets only its own secrets (deploy.yml).
        step_secrets = {
            "build": {"VERCEL_TOKEN": VERCEL_TOKEN},
            "migrate": {"DATABASE_URL_MIGRATIONS": DB_URL},
            "release": {"VERCEL_TOKEN": VERCEL_TOKEN, "GH_TOKEN": GH_TOKEN},
        }
        ran: list[str] = []
        for phase in PHASES:
            ran.append(phase)
            result = subprocess.run(  # noqa: S603 - fixed argv, test-only environment
                [BASH, str(SCRIPT), phase],
                cwd=self.work,
                env=env | step_secrets[phase] | extra,
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            self.output += result.stdout + result.stderr
            if result.returncode != 0:
                break
        self.failed = result.returncode != 0
        return ran

    @property
    def log(self) -> list[str]:
        path = self.state / "log"
        return path.read_text().splitlines() if path.exists() else []

    def index(self, prefix: str) -> int:
        hits = [i for i, line in enumerate(self.log) if line.startswith(prefix)]
        assert hits, f"no call starting with {prefix!r} in {self.log}"
        return hits[0]

    def calls(self, prefix: str) -> list[str]:
        return [line for line in self.log if line.startswith(prefix)]

    @property
    def serving(self) -> str:
        return (self.state / "serving").read_text().strip()

    def created(self) -> dict[str, Any]:
        deps: list[dict[str, Any]] = json.loads((self.state / "gh.json").read_text())["deployments"]
        mine = [d for d in deps if d["id"] >= self.first_id]
        assert len(mine) == 1, mine
        return mine[0]

    def all_output(self) -> str:
        summary = self.summary.read_text() if self.summary.exists() else ""
        return self.output + summary


@pytest.fixture
def pipe(tmp_path: Path) -> Pipeline:
    return Pipeline(tmp_path)


# ------------------------------------------------ AC1: build once, migrate, stage, smoke, promote


def test_ac1_merge_builds_once_migrates_stages_smokes_then_promotes(pipe: Pipeline) -> None:
    assert pipe.run() == list(PHASES)
    assert not pipe.failed, pipe.output

    builds = pipe.calls("vercel build")
    assert len(builds) == 1, builds
    assert "--prod" in builds[0].split()
    deploys = pipe.calls("vercel deploy")
    assert len(deploys) == 1, deploys
    assert {"--prebuilt", "--prod", "--skip-domain"} <= set(deploys[0].split())
    assert pipe.calls("vercel promote") == [f"vercel promote {NEW_DPL} --yes --timeout 3m"]

    build = pipe.index("vercel build")
    migrate = pipe.index("make be-migrate")
    deploy = pipe.index("vercel deploy")
    smoke = pipe.index("vercel curl /api/v1/healthz")
    promote = pipe.index("vercel promote")
    assert build < migrate < deploy < smoke < promote
    assert pipe.serving == NEW_DPL


def test_ac1_smoke_targets_the_staged_deployment_with_the_bypass_secret(pipe: Pipeline) -> None:
    pipe.run(VERCEL_AUTOMATION_BYPASS_SECRET=BYPASS)
    assert not pipe.failed, pipe.output
    smoke = pipe.index(f"curl https://{STAGED_HOST}/api/v1/healthz [bypass]")
    assert pipe.index("vercel deploy") < smoke < pipe.index("vercel promote")


@pytest.mark.parametrize("bypass", ["", BYPASS])
def test_ac1_failed_staged_smoke_never_promotes(pipe: Pipeline, bypass: str) -> None:
    pipe.run(QA_STAGED_DOWN="1", VERCEL_AUTOMATION_BYPASS_SECRET=bypass)
    assert pipe.failed
    assert pipe.calls("vercel deploy"), "the staged deployment should have been created"
    assert pipe.calls("vercel promote") == []
    assert pipe.calls("vercel rollback") == []
    assert pipe.serving == OLD_DPL


# ------------------------------------------------ AC2/AC3: rollback promotes the recorded good id


def test_ac2_failed_post_deploy_check_promotes_the_last_recorded_good_deployment(
    pipe: Pipeline,
) -> None:
    pipe.run(QA_NEW_BROKEN="1")
    assert pipe.failed
    assert [c.split()[2] for c in pipe.calls("vercel promote")] == [NEW_DPL, GOOD_DPL]
    assert pipe.calls("vercel rollback") == []
    assert pipe.serving == GOOD_DPL, "production should serve the last good deployment again"


def test_ac3_last_good_is_read_from_deploy_vercel_production_deployments(pipe: Pipeline) -> None:
    pipe.run(QA_NEW_BROKEN="1")
    listing = pipe.calls("gh list deployments")
    assert listing, "the last good id must be read back from GitHub Deployments"
    query = listing[0]
    assert "task=deploy%3Avercel" in query or "task=deploy:vercel" in query
    assert "environment=production" in query
    # Deployment 8 (other task) and 9 (Preview) are newer and successful but not ours;
    # 7 is ours but failed; 6 is the newest successful deploy:vercel production deployment.
    assert pipe.serving == GOOD_DPL


# ------------------------------------------------ AC4: migrations after build, before any deploy


def test_ac4_migration_runs_with_the_production_migrations_url(pipe: Pipeline) -> None:
    pipe.run()
    assert pipe.calls("make be-migrate") == ["make be-migrate [migrations-url]"]


def test_ac4_failing_migration_stops_the_run_before_any_deploy(pipe: Pipeline) -> None:
    assert pipe.run(QA_MIGRATE_RC="1") == ["build", "migrate"]
    assert pipe.failed
    assert pipe.calls("vercel deploy") == []
    assert pipe.calls("vercel promote") == []
    assert pipe.calls("gh ") == []
    assert pipe.serving == OLD_DPL


def _steps() -> list[dict[str, Any]]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    steps: list[dict[str, Any]] = loaded["jobs"]["deploy"]["steps"]
    return steps


def test_ac4_workflow_cannot_reach_the_deploy_after_a_failed_migration() -> None:
    """The phase-by-phase emulation above is faithful only if no later step overrides failure."""
    steps = _steps()
    runs = [s.get("run", "") for s in steps]
    migrate = next(i for i, r in enumerate(runs) if r.strip().endswith("deploy.sh migrate"))
    release = next(i for i, r in enumerate(runs) if r.strip().endswith("deploy.sh release"))
    build = next(i for i, r in enumerate(runs) if r.strip().endswith("deploy.sh build"))
    assert build < migrate < release
    for step in steps:
        assert not step.get("continue-on-error"), step.get("name")
    for step in steps[migrate:]:
        if step.get("uses", "").startswith("actions/upload-artifact@"):
            # DRO-29: the smoke trace upload may run after a failure; it runs nothing and
            # gets no secrets, so it cannot deploy.
            assert "run" not in step and "env" not in step, step.get("name")
            assert step.get("if") == "failure()", step.get("name")
            continue
        assert "if" not in step, f"{step.get('name')} could run after a failed migration"
    env = steps[migrate].get("env", {})
    assert env.get("DATABASE_URL_MIGRATIONS") == "${{ secrets.DATABASE_URL_MIGRATIONS }}"
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    assert loaded["jobs"]["deploy"]["environment"] == "production"


# ------------------------------------------------ AC5: every run records a GitHub Deployment


def test_ac5_successful_run_records_the_dpl_id_and_success(pipe: Pipeline) -> None:
    pipe.run()
    dep = pipe.created()
    assert dep["task"] == "deploy:vercel"
    assert dep["environment"] == "production"
    assert dep["ref"] == "f" * 40
    assert dep["payload"]["vercel_deployment_id"] == NEW_DPL
    assert dep["statuses"][0]["state"] == "success"
    assert pipe.index("gh create deployment") < pipe.index("vercel promote")


@pytest.mark.parametrize(
    "failure", [{"QA_STAGED_DOWN": "1"}, {"QA_NEW_BROKEN": "1"}], ids=["smoke", "post-deploy"]
)
def test_ac5_failed_run_records_the_dpl_id_and_failure(
    pipe: Pipeline, failure: dict[str, str]
) -> None:
    pipe.run(**failure)
    assert pipe.failed
    dep = pipe.created()
    assert dep["payload"]["vercel_deployment_id"] == NEW_DPL
    assert dep["statuses"][0]["state"] == "failure"


def test_ac5_a_recorded_success_is_the_next_runs_rollback_target(tmp_path: Path) -> None:
    """Run 1 succeeds; run 2 breaks production and must return to run 1's deployment."""
    first = Pipeline(tmp_path / "one", history=[])
    first.run()
    assert not first.failed, first.output
    history: list[dict[str, Any]] = json.loads((first.state / "gh.json").read_text())["deployments"]
    for dep in history:
        dep["payload"]["vercel_deployment_id"] = GOOD_DPL  # run 1's dpl, renamed for clarity
    second = Pipeline(tmp_path / "two", history=history)
    # Production serves something else, so only the recorded id can lead back to GOOD_DPL.
    (second.state / "serving").write_text(OLD_DPL)
    second.run(QA_NEW_BROKEN="1")
    assert second.failed
    assert [c.split()[2] for c in second.calls("vercel promote")] == [NEW_DPL, GOOD_DPL]
    assert second.serving == GOOD_DPL


# ------------------------------------------------ AC6: spike removed


def test_ac6_spike_workflow_and_script_are_removed() -> None:
    assert not (ROOT / ".github" / "workflows" / "deploy-spike.yml").exists()
    assert not (ROOT / ".github" / "scripts" / "deploy-spike.sh").exists()
    for path in (ROOT / ".github").rglob("*"):
        if path.is_file():
            assert "deploy-spike" not in path.read_text(errors="ignore"), path


# ------------------------------------------------ secrets


@pytest.mark.parametrize(
    "scenario",
    [{}, {"QA_STAGED_DOWN": "1"}, {"QA_NEW_BROKEN": "1"}, {"QA_MIGRATE_RC": "1"}],
    ids=["success", "smoke-fails", "rollback", "migration-fails"],
)
def test_secrets_are_never_printed(pipe: Pipeline, scenario: dict[str, str]) -> None:
    pipe.run(VERCEL_AUTOMATION_BYPASS_SECRET=BYPASS, **scenario)
    printed = pipe.all_output()
    for secret in SECRETS:
        assert secret not in printed, "a secret reached the log or the job summary"
