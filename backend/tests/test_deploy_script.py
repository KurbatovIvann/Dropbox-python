"""Unit tests for .github/scripts/deploy.sh and deploy.yml (DRO-20).

The script runs with fake `vercel`, `curl`, `gh` and `make` first on PATH, so nothing reaches
Vercel, GitHub or a database. The fakes share state through files in a temporary directory:
`serving` is the deployment the production domain serves, `promotes` and `statuses` record
what the script did, `created.json` is the GitHub Deployment it created. Every `dpl_` id is a
READY production deployment of project `prj_x` unless FAKE_PROJECT_<id>, FAKE_TARGET_<id> or
FAKE_READY_<id> say otherwise; FAKE_FLIP_<id> makes it a preview after its first lookup.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "deploy.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"
BASH = shutil.which("bash") or "/bin/bash"
TOKEN = "fake-token-for-tests"  # noqa: S105 - fake value
DB_URL = "postgresql://dbx_migrator:s3cret@ep-x.eu-central-1.aws.neon.tech/neondb"
POOLED = "postgresql://dbx_migrator:s3cret@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"
DOMAIN = "dropbox-python.vercel.app"
STAGED = "dbx-new.vercel.app"

# What /readyz answers: the app's 200 body, and its 503 problem body (fakes print the latter
# only to a request without --fail, as curl does). FAKE_READYZ_REASON overrides the storage reason.
READYZ = r"""
READY='{"status":"ok","checks":[{"name":"postgres","ok":true,"reason":null},'
READY+='{"name":"storage","ok":true,"reason":null}]}'
NOT_READY=${FAKE_NOT_READY_BODY:-}
[[ -n "$NOT_READY" ]] || NOT_READY=$(jq -cn --arg r "${FAKE_READYZ_REASON:-HTTP 403}" '{
  type: "about:blank", title: "Service not ready", status: 503,
  checks: [{name: "postgres", ok: true, reason: null},
  {name: "storage", ok: false, reason: $r}]}')
# The smoke user's credentials must never reach this tool.
[[ -n "${SMOKE_USER_EMAIL:-}${SMOKE_USER_PASSWORD:-}" ]] && echo "${0##*/}" >> "$STATE/leaks"
"""

FAKE_VERCEL = (
    r"""#!/usr/bin/env bash
"""
    + READYZ
    + r"""
[[ "$1" == --token ]] && shift 2
case "$1" in
  pull) mkdir -p .vercel && echo 'DBX_SECRET=x' > .vercel/.env.production.local ;;
  build)
    env > "$STATE/build_env"
    [[ -n "${FAKE_BUILD_QUIET:-}" ]] || echo "preview-migrate: skipped (VERCEL_ENV=$VERCEL_ENV; x)"
    mkdir -p .vercel/output/static .vercel/output/functions/index.func
    echo '<div id="root"></div>' > .vercel/output/static/index.html
    echo "{\"runtime\": \"${FAKE_RUNTIME:-python3.13}\"}" \
      > .vercel/output/functions/index.func/.vc-config.json
    exit "${FAKE_BUILD_EXIT:-0}" ;;
  deploy)
    [[ -n "${FAKE_DEPLOY_FAIL:-}" ]] && { echo "deploy error" >&2; exit 1; }
    echo "https://dbx-new.vercel.app" ;;
  curl)
    [[ " $* " == *" --no-color "* ]] && exit 2
    case "$2" in
      /api/v1/healthz) ok='{"status":"ok"}'; echo "${FAKE_STAGED_HEALTH:-$ok}" ;;
      /api/v1/readyz)
        echo readyz >> "$STATE/events"
        if [[ -n "${FAKE_STAGED_NOT_READY:-}" ]]; then
          [[ " $* " == *" --fail "* ]] && exit 22
          echo "$NOT_READY"; exit 0
        fi
        echo "$READY" ;;
    esac ;;
  promote)
    echo "$2" >> "$STATE/promotes"
    echo "promote $2" >> "$STATE/events"
    [[ " ${FAKE_PROMOTE_FAIL:-} " == *" $2 "* ]] && exit 1
    echo "$2" > "$STATE/serving" ;;
  *) exit 3 ;;
esac
"""
)

FAKE_CURL = (
    r"""#!/usr/bin/env bash
"""
    + READYZ
    + r"""
url="${*: -1}"
serving=$(cat "$STATE/serving")
case "$url" in
  *"/v13/deployments/dbx-new.vercel.app?"*) echo '{"id":"dpl_new"}' ;;
  *"/v13/deployments/dropbox-python.vercel.app?"*) echo "{\"id\":\"$serving\"}" ;;
  https://dropbox-python.vercel.app/api/v1/healthz)
    [[ "$serving" == dpl_new && -n "${FAKE_NEW_BROKEN:-}" ]] && exit 22
    echo '{"status":"ok"}' ;;
  https://dropbox-python.vercel.app/) echo '<div id="root"></div>' ;;
  https://dbx-new.vercel.app/api/v1/healthz) echo '{"status":"ok"}' ;;
  https://dbx-new.vercel.app/api/v1/readyz)
    echo readyz >> "$STATE/events"
    if [[ -n "${FAKE_STAGED_NOT_READY:-}" ]]; then
      [[ "$1" == -f* ]] && exit 22
      echo "$NOT_READY"; exit 0
    fi
    echo "$READY" ;;
  *"/v13/deployments/dpl_"*)
    id=${url#*/v13/deployments/}; id=${id%%\?*}
    echo "$id" >> "$STATE/lookups"
    p="FAKE_PROJECT_$id"; t="FAKE_TARGET_$id"; r="FAKE_READY_$id"; f="FAKE_FLIP_$id"
    target=${!t:-production}
    if [[ -n "${!f:-}" ]]; then
      [[ -e "$STATE/seen_$id" ]] && target=preview
      touch "$STATE/seen_$id"
    fi
    jq -n --arg id "$id" --arg p "${!p:-prj_x}" --arg t "$target" --arg r "${!r:-READY}" \
      '{id: $id, projectId: $p, target: $t, readyState: $r}' ;;
  *) exit 6 ;;
esac
"""
)

FAKE_GH = r"""#!/usr/bin/env bash
[[ -n "${SMOKE_USER_EMAIL:-}${SMOKE_USER_PASSWORD:-}" ]] && echo gh >> "$STATE/leaks"
shift  # api
path=$1; shift
jqexpr=""; write=""; fields=()
while (($#)); do
  case "$1" in
    --jq) jqexpr=$2; shift 2 ;;
    --input) cat > "$STATE/created.json"; write=1; shift 2 ;;
    -f) fields+=("$2"); write=1; shift 2 ;;
    *) shift ;;
  esac
done
out() { if [[ -n "$jqexpr" ]]; then jq -r "$jqexpr"; else cat; fi; }
dep() { echo "{\"id\": $1, \"creator\": {\"login\": \"${2:-github-actions[bot]}\"}}"; }
case "$path" in
  */deployments) echo '{"id": 101}' | out ;;
  */deployments/101/statuses)
    printf '%s\n' "${fields[@]}" | sed -n 's/^state=//p' >> "$STATE/statuses" ;;
  */deployments\?*) one="[$(dep 7)]"; echo "${FAKE_GH_DEPLOYMENTS:-$one}" | out ;;
  */deployments/*/statuses\?*)
    id=${path%/statuses*}; id=${id##*/}
    var="FAKE_GH_STATE_$id"; echo "[{\"state\": \"${!var:-success}\"}]" | out ;;
  */deployments/*)
    id=${path##*/}; var="FAKE_GH_DPL_$id"
    jq -n --arg d "${!var-dpl_good$id}" '{payload: {vercel_deployment_id: $d}}' | out ;;
  *) exit 4 ;;
esac
"""

FAKE_MAKE = """#!/bin/sh
printf '%s\\n' "$*" > "$STATE/make_args"
env > "$STATE/make_env"
case "$1" in
  fe-smoke | fe-smoke-user)
    # One line per browser smoke: target, URL, whether the bypass secret and the smoke user were
    # passed (never their values), and what production served at that moment.
    bypass=no; [ -n "${VERCEL_AUTOMATION_BYPASS_SECRET:-}" ] && bypass=yes
    user=no; [ -n "${SMOKE_USER_EMAIL:-}${SMOKE_USER_PASSWORD:-}" ] && user=yes
    echo "$1 $E2E_BASE_URL bypass=$bypass user=$user $(cat "$STATE/serving")" >> "$STATE/smokes"
    echo "smoke $1" >> "$STATE/events"
    case " ${FAKE_SMOKE_FAIL:-} " in *" $1 "*) exit 1 ;; esac ;;
esac
exit "${FAKE_MAKE_EXIT:-0}"
"""


def run(tmp_path: Path, phase: str, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    state = tmp_path / "state"
    work = tmp_path / "work"
    for d in (bin_dir, state, work):
        d.mkdir(exist_ok=True)
    for name, body in (("vercel", FAKE_VERCEL), ("curl", FAKE_CURL), ("gh", FAKE_GH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (bin_dir / "make").write_text(FAKE_MAKE)
    (bin_dir / "make").chmod(0o755)
    (work / ".python-version").write_text("3.13\n")
    if not (state / "serving").exists():
        (state / "serving").write_text("dpl_old\n")
    base = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STATE": str(state),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "VERCEL_TOKEN": TOKEN,
        "VERCEL_ORG_ID": "team_x",
        "VERCEL_PROJECT_ID": "prj_x",
        "PROD_DOMAIN": DOMAIN,
        "GH_TOKEN": "gh-token",
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_SHA": "abc123",
        "POLL_SECONDS": "0",
        "PROMOTE_WAIT_TRIES": "3",
        "WATCH_SECONDS": "0",
        "WATCH_INTERVAL": "0",
    }
    return subprocess.run(  # noqa: S603 - fixed argv, test-only environment
        [BASH, str(SCRIPT), phase],
        cwd=work,
        env=base | env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def deps(*ids: int, creator: str = "github-actions[bot]") -> str:
    return json.dumps([{"id": i, "creator": {"login": creator}} for i in ids])


def lines(tmp_path: Path, name: str) -> list[str]:
    path = tmp_path / "state" / name
    return path.read_text().split() if path.exists() else []


def serving(tmp_path: Path) -> str:
    return (tmp_path / "state" / "serving").read_text().strip()


# ---------------------------------------------------------------- release


def test_release_stages_smokes_promotes_and_records_success(tmp_path: Path) -> None:
    result = run(tmp_path, "release")
    assert result.returncode == 0, result.stdout + result.stderr
    assert lines(tmp_path, "promotes") == ["dpl_new"]
    assert serving(tmp_path) == "dpl_new"
    assert lines(tmp_path, "statuses") == ["in_progress", "success"]
    created = json.loads((tmp_path / "state" / "created.json").read_text())
    assert created["task"] == "deploy:vercel"
    assert created["environment"] == "production"
    assert created["ref"] == "abc123"
    assert created["required_contexts"] == []
    assert created["payload"]["vercel_deployment_id"] == "dpl_new"
    assert "staged /readyz: ready" in result.stdout
    # No bypass secret and no smoke user outside GitHub Actions: both browser smokes are
    # skipped with a note.
    assert "anonymous browser smoke will be skipped on staged" in result.stdout
    assert "signed-in browser smoke will be skipped on the domain" in result.stdout
    assert not (tmp_path / "state" / "smokes").exists()


def test_failed_staged_smoke_never_promotes(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_STAGED_HEALTH='{"status":"down"}')
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == []
    assert serving(tmp_path) == "dpl_old"
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]
    assert "production unchanged" in result.stdout


def test_failed_post_deploy_check_promotes_the_last_good_deployment(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1")
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]
    assert serving(tmp_path) == "dpl_good7"
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]
    assert "rolled back: production serves dpl_good7" in result.stdout


def test_last_good_skips_deployments_whose_latest_status_is_not_success(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        "release",
        FAKE_NEW_BROKEN="1",
        FAKE_GH_DEPLOYMENTS=deps(101, 9, 8, 7),
        FAKE_GH_STATE_9="failure",
        FAKE_GH_STATE_8="in_progress",
    )
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]


def test_without_a_recorded_good_deployment_rollback_uses_the_one_serving_before(
    tmp_path: Path,
) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_GH_DEPLOYMENTS="[]")
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_old"]
    assert serving(tmp_path) == "dpl_old"


def test_failed_promote_still_restores_the_last_good_deployment(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_PROMOTE_FAIL="dpl_new")
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]


def test_failed_rollback_is_reported(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_PROMOTE_FAIL="dpl_good7")
    assert result.returncode == 1
    assert "ROLLBACK FAILED" in result.stdout
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]


INJECTED = "::error::injected"


@pytest.mark.parametrize(
    "bad",
    [
        {"FAKE_TARGET_dpl_good9": "preview"},
        {"FAKE_PROJECT_dpl_good9": "prj_other"},
        {"FAKE_READY_dpl_good9": "ERROR"},
        {"FAKE_GH_DPL_9": "--yes"},
        {"FAKE_GH_DPL_9": f"dpl_good9\n{INJECTED}"},
        {"FAKE_GH_DPL_9": ""},
    ],
    ids=["preview", "other-project", "not-ready", "dashes", "newline", "empty"],
)
def test_last_good_skips_an_invalid_rollback_target(tmp_path: Path, bad: dict[str, str]) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_GH_DEPLOYMENTS=deps(9, 7), **bad)
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]
    assert serving(tmp_path) == "dpl_good7"
    assert "skipped GitHub Deployment 9" in result.stdout + result.stderr
    printed = result.stdout + result.stderr + (tmp_path / "summary.md").read_text()
    assert "--yes" not in printed
    assert INJECTED not in printed


@pytest.mark.parametrize("dpl", ["--yes", f"dpl_x\n{INJECTED}"], ids=["dashes", "newline"])
def test_a_malformed_id_never_reaches_a_command_line(tmp_path: Path, dpl: str) -> None:
    run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_GH_DEPLOYMENTS=deps(9, 7), FAKE_GH_DPL_9=dpl)
    looked_up = (tmp_path / "state" / "lookups").read_text()
    assert "--yes" not in looked_up
    assert INJECTED not in looked_up


def test_last_good_skips_records_not_created_by_github_actions(tmp_path: Path) -> None:
    listing = json.loads(deps(9, creator="someone")) + json.loads(deps(7))
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_GH_DEPLOYMENTS=json.dumps(listing))
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]
    assert "dpl_good9" not in lines(tmp_path, "lookups")


def test_an_invalid_serving_fallback_is_refused(tmp_path: Path) -> None:
    result = run(
        tmp_path,
        "release",
        FAKE_NEW_BROKEN="1",
        FAKE_GH_DEPLOYMENTS=deps(9),
        FAKE_TARGET_dpl_good9="preview",
        FAKE_TARGET_dpl_old="preview",
    )
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new"]
    assert "no validated last known good deployment" in result.stdout
    assert "refusing to roll back" in result.stdout
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]


def test_rollback_revalidates_the_target_right_before_promote(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1", FAKE_FLIP_dpl_good7="1")
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new"]
    assert "refusing to promote it" in result.stdout
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]


def test_failed_vercel_deploy_stops_before_any_record_or_promote(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_DEPLOY_FAIL="1")
    assert result.returncode == 1
    assert not (tmp_path / "state" / "created.json").exists()
    assert lines(tmp_path, "promotes") == []


def test_staged_smoke_never_passes_no_color_to_vercel_curl(tmp_path: Path) -> None:
    # The fake `vercel curl` exits 2 on --no-color, which would fail the smoke.
    assert run(tmp_path, "release").returncode == 0


def test_release_never_prints_the_token(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_NEW_BROKEN="1")
    assert TOKEN not in result.stdout + result.stderr
    assert TOKEN not in (tmp_path / "summary.md").read_text()


# ---------------------------------------------------------------- browser smoke (DRO-29)

SMOKE_EMAIL = "smoke-user@example.test"
SMOKE_PASSWORD = "smoke-password-for-tests"  # noqa: S105 - fake value
BYPASS = "bypass-secret-for-tests"
SMOKE_USER = {
    "SMOKE_USER_EMAIL": SMOKE_EMAIL,
    "SMOKE_USER_PASSWORD": SMOKE_PASSWORD,
    "VERCEL_AUTOMATION_BYPASS_SECRET": BYPASS,
}


def smokes(tmp_path: Path) -> list[list[str]]:
    path = tmp_path / "state" / "smokes"
    return [line.split() for line in path.read_text().splitlines()] if path.exists() else []


def test_staged_runs_readyz_then_the_anonymous_smoke_then_promotes(tmp_path: Path) -> None:
    result = run(tmp_path, "release", **SMOKE_USER)
    assert result.returncode == 0, result.stdout + result.stderr
    events = (tmp_path / "state" / "events").read_text().splitlines()
    assert events == ["readyz", "smoke fe-smoke", "promote dpl_new", "smoke fe-smoke-user"]
    assert smokes(tmp_path) == [
        # Staged: anonymous only, with the bypass secret, without the smoke user.
        ["fe-smoke", f"https://{STAGED}", "bypass=yes", "user=no", "dpl_old"],
        # After promote: the signed-in smoke on the public domain, without the bypass secret.
        ["fe-smoke-user", f"https://{DOMAIN}", "bypass=no", "user=yes", "dpl_new"],
    ]
    assert lines(tmp_path, "statuses") == ["in_progress", "success"]
    assert "anonymous browser smoke passed on staged" in result.stdout
    assert f"signed-in browser smoke passed on https://{DOMAIN}" in result.stdout


def test_failed_staged_anonymous_smoke_never_promotes(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_SMOKE_FAIL="fe-smoke", **SMOKE_USER)
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == []
    assert [s[0] for s in smokes(tmp_path)] == ["fe-smoke"]
    assert serving(tmp_path) == "dpl_old"
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]
    summary = (tmp_path / "summary.md").read_text()
    assert "anonymous browser smoke failed on staged" in summary
    assert "Playwright annotations" in summary
    assert "production unchanged" in summary


def test_failed_signed_in_smoke_on_the_domain_rolls_back(tmp_path: Path) -> None:
    result = run(tmp_path, "release", FAKE_SMOKE_FAIL="fe-smoke-user", **SMOKE_USER)
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == ["dpl_new", "dpl_good7"]
    assert serving(tmp_path) == "dpl_good7"
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]
    summary = (tmp_path / "summary.md").read_text()
    assert f"signed-in browser smoke failed on https://{DOMAIN}" in summary
    assert "rolled back: production serves dpl_good7 again" in summary


@pytest.mark.parametrize("missing", ["SMOKE_USER_EMAIL", "SMOKE_USER_PASSWORD"])
def test_github_actions_without_the_smoke_user_never_promotes(tmp_path: Path, missing: str) -> None:
    env = SMOKE_USER | {missing: "", "GITHUB_ACTIONS": "true"}
    result = run(tmp_path, "release", **env)
    assert result.returncode == 1
    assert smokes(tmp_path) == []
    assert lines(tmp_path, "promotes") == []
    assert lines(tmp_path, "statuses") == ["in_progress", "failure"]
    assert "is not set in the production environment" in result.stdout


def test_github_actions_without_the_bypass_secret_never_promotes(tmp_path: Path) -> None:
    env = SMOKE_USER | {"VERCEL_AUTOMATION_BYPASS_SECRET": "", "GITHUB_ACTIONS": "true"}
    result = run(tmp_path, "release", **env)
    assert result.returncode == 1
    assert smokes(tmp_path) == []
    assert lines(tmp_path, "promotes") == []
    assert "VERCEL_AUTOMATION_BYPASS_SECRET is not set" in result.stdout


@pytest.mark.parametrize("bypass", [BYPASS, ""])
def test_staged_readyz_not_ready_never_promotes_and_names_the_failing_check(
    tmp_path: Path, bypass: str
) -> None:
    env = SMOKE_USER | {"VERCEL_AUTOMATION_BYPASS_SECRET": bypass}
    result = run(tmp_path, "release", FAKE_STAGED_NOT_READY="1", **env)
    assert result.returncode == 1
    assert lines(tmp_path, "promotes") == []
    assert smokes(tmp_path) == []
    assert "/api/v1/readyz is not ready" in result.stdout
    # Check names and reasons reach the annotation and the summary.
    want = "(postgres=ok, storage=HTTP 403)"
    assert f"::error title=deploy::smoke: /api/v1/readyz is not ready on staged dpl_new {want}" in (
        result.stdout
    )
    assert want in (tmp_path / "summary.md").read_text()


def test_staged_readyz_ready_lists_its_checks(tmp_path: Path) -> None:
    result = run(tmp_path, "release", **SMOKE_USER)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "staged /readyz: ready (postgres=ok, storage=ok)" in result.stdout


def test_readyz_reasons_cannot_inject_workflow_commands(tmp_path: Path) -> None:
    reason = "HTTP 403\n::warning::x %0A $(id) `id` <b>" + "A" * 300
    result = run(
        tmp_path, "release", FAKE_STAGED_NOT_READY="1", FAKE_READYZ_REASON=reason, **SMOKE_USER
    )
    assert result.returncode == 1
    error = next(line for line in result.stdout.splitlines() if "readyz is not ready" in line)
    assert "::warning::" not in result.stdout
    assert "$(" not in error and "`" not in error and "<" not in error and "%" not in error
    assert "storage=HTTP 403" in error
    assert len(error) < 400


def test_readyz_without_checks_says_so(tmp_path: Path) -> None:
    body = "<html>Authentication Required</html>"
    result = run(
        tmp_path, "release", FAKE_STAGED_NOT_READY="1", FAKE_NOT_READY_BODY=body, **SMOKE_USER
    )
    assert result.returncode == 1
    assert "not ready on staged dpl_new (no checks in the response)" in result.stdout


@pytest.mark.parametrize("fail", ["", "fe-smoke", "fe-smoke-user"])
def test_only_the_signed_in_smoke_gets_the_smoke_user(tmp_path: Path, fail: str) -> None:
    result = run(tmp_path, "release", FAKE_SMOKE_FAIL=fail, **SMOKE_USER)
    assert lines(tmp_path, "leaks") == [], result.stdout
    for smoke in smokes(tmp_path):
        assert smoke[3] == ("user=yes" if smoke[0] == "fe-smoke-user" else "user=no")


@pytest.mark.parametrize("fail", ["", "fe-smoke", "fe-smoke-user"])
def test_release_never_prints_the_smoke_credentials(tmp_path: Path, fail: str) -> None:
    result = run(tmp_path, "release", FAKE_SMOKE_FAIL=fail, **SMOKE_USER)
    printed = result.stdout + result.stderr + (tmp_path / "summary.md").read_text()
    for secret in (SMOKE_EMAIL, SMOKE_PASSWORD, BYPASS):
        assert secret not in printed


# ---------------------------------------------------------------- build


def test_build_checks_runtime_static_output_and_production_env(tmp_path: Path) -> None:
    result = run(tmp_path, "build")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "VERCEL_ENV=production" in (tmp_path / "state" / "build_env").read_text()
    assert "runtime python3.13" in result.stdout


@pytest.mark.parametrize("build_exit", ["0", "1"], ids=["success", "failure"])
def test_build_removes_the_pulled_env_files(tmp_path: Path, build_exit: str) -> None:
    result = run(tmp_path, "build", FAKE_BUILD_EXIT=build_exit)
    assert result.returncode == int(build_exit), result.stdout + result.stderr
    vercel_dir = tmp_path / "work" / ".vercel"
    assert vercel_dir.is_dir()
    assert list(vercel_dir.glob(".env*")) == []


def test_build_fails_when_the_runtime_differs_from_python_version(tmp_path: Path) -> None:
    result = run(tmp_path, "build", FAKE_RUNTIME="python3.12")
    assert result.returncode == 1
    assert "want python3.13" in result.stdout


def test_build_fails_unless_preview_migrate_reports_a_skip(tmp_path: Path) -> None:
    result = run(tmp_path, "build", FAKE_BUILD_QUIET="1")
    assert result.returncode == 1
    assert "preview-migrate" in result.stdout


def test_failed_build_fails(tmp_path: Path) -> None:
    assert run(tmp_path, "build", FAKE_BUILD_EXIT="1").returncode == 1


# ---------------------------------------------------------------- migrate


def test_migrate_runs_be_migrate_as_production_with_the_direct_url(tmp_path: Path) -> None:
    result = run(tmp_path, "migrate", DATABASE_URL_MIGRATIONS=DB_URL)
    assert result.returncode == 0, result.stdout + result.stderr
    assert lines(tmp_path, "make_args") == ["be-migrate"]
    env = dict(
        line.split("=", 1)
        for line in (tmp_path / "state" / "make_env").read_text().splitlines()
        if "=" in line
    )
    assert env["DBX_MIGRATIONS_DATABASE_URL"] == DB_URL
    assert env["DBX_ENVIRONMENT"] == "production"
    assert env["UV_LOCKED"] == "1"
    assert "DATABASE_URL_MIGRATIONS" not in env


@pytest.mark.parametrize("url", ["", POOLED])
def test_migrate_refuses_a_missing_or_pooled_url(tmp_path: Path, url: str) -> None:
    result = run(tmp_path, "migrate", DATABASE_URL_MIGRATIONS=url)
    assert result.returncode == 1
    assert not (tmp_path / "state" / "make_args").exists()


def test_failed_migration_stops_the_run(tmp_path: Path) -> None:
    result = run(tmp_path, "migrate", DATABASE_URL_MIGRATIONS=DB_URL, FAKE_MAKE_EXIT="2")
    assert result.returncode == 1
    assert "nothing was deployed" in result.stdout
    assert "s3cret" not in result.stdout + result.stderr


def test_unknown_phase_is_rejected(tmp_path: Path) -> None:
    assert run(tmp_path, "rollback").returncode == 2


# ---------------------------------------------------------------- workflow


def workflow() -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text())
    return loaded


def test_workflow_runs_on_main_in_production_without_cancelling() -> None:
    wf = workflow()
    assert wf[True]["push"]["branches"] == ["main"]  # YAML 1.1 reads `on` as True
    assert "workflow_dispatch" in wf[True]
    assert wf["concurrency"] == {"group": "production-deploy", "cancel-in-progress": False}
    job = wf["jobs"]["deploy"]
    assert job["environment"] == "production"
    assert "AGENTS_PAUSED" in job["if"]


def test_workflow_builds_then_migrates_then_releases_with_scoped_secrets() -> None:
    steps = workflow()["jobs"]["deploy"]["steps"]
    phases = [s["run"].split()[-1] for s in steps if "deploy.sh" in s.get("run", "")]
    assert phases == ["build", "migrate", "release"]
    for step in steps:
        env = step.get("env", {})
        has_db = "DATABASE_URL_MIGRATIONS" in env
        assert has_db == step.get("run", "").endswith("deploy.sh migrate"), step.get("name")


def test_workflow_pins_actions_to_a_sha() -> None:
    for step in workflow()["jobs"]["deploy"]["steps"]:
        if "uses" in step:
            assert len(step["uses"].split("@")[1]) == 40, step["uses"]


def test_only_the_release_step_gets_the_smoke_user() -> None:
    steps = workflow()["jobs"]["deploy"]["steps"]
    for step in steps:
        env = step.get("env", {})
        is_release = step.get("run", "").endswith("deploy.sh release")
        for name in ("SMOKE_USER_EMAIL", "SMOKE_USER_PASSWORD"):
            if is_release:
                assert env[name] == f"${{{{ secrets.{name} }}}}"
            else:
                assert name not in env, step.get("name")


def test_playwright_is_installed_before_the_release() -> None:
    runs = [s.get("run", "") for s in workflow()["jobs"]["deploy"]["steps"]]
    install = runs.index("make fe-e2e-install")
    release = next(i for i, r in enumerate(runs) if r.endswith("deploy.sh release"))
    assert install < release


def test_no_smoke_trace_or_artifact_is_uploaded() -> None:
    # The repository is public: a Playwright trace would hold the smoke user's email and tokens.
    for step in workflow()["jobs"]["deploy"]["steps"]:
        assert "upload-artifact" not in step.get("uses", ""), step.get("name")
    makefile = (ROOT / "Makefile").read_text()
    for target in ("fe-smoke:", "fe-smoke-user:"):
        assert target in makefile
    assert "--trace=off" in makefile


def test_spike_files_are_gone() -> None:
    assert not (ROOT / ".github" / "workflows" / "deploy-spike.yml").exists()
    assert not (ROOT / ".github" / "scripts" / "deploy-spike.sh").exists()
