#!/usr/bin/env bash
# One production run of the stale-upload sweep (DRO-41; the job is DRO-38).
# Called only by .github/workflows/sweep-uploads.yml in the GitHub Environment `production`,
# from the repository root after `uv sync --frozen --no-dev`. It expects:
#
#   DBX_DATABASE_URL               pooled Neon URL of the DML role (dbx_app); the DDL role
#                                  dbx_migrator and the owner neondb_owner are refused
#   DBX_STORAGE_ENDPOINT_URL, DBX_STORAGE_BUCKET,
#   DBX_STORAGE_ACCESS_KEY_ID, DBX_STORAGE_SECRET_ACCESS_KEY
#                                  R2 bucket and a key with HEAD and DELETE on it
#
# and runs `python -m dbx.jobs.sweep_uploads`, whose exit code it keeps: 0 done, 1 some uploads
# failed (retried next run) or the job crashed, 2 configuration error.
#
# Diagnostics: cloud agents read annotations and the job summary, not Actions logs, so every
# outcome ends up there. The repository is public, so its logs are too: the script prints only
# the job's count line, its config error (field names, never values), and for a crash the
# traceback frames and the exception type. Exception messages are never printed, because a
# database error carries the statement's parameters (user ids, object keys).
set -euo pipefail

SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
TMP=${RUNNER_TEMP:-$(mktemp -d)}
LOG="$TMP/sweep.log"

note() { echo "::notice title=sweep::$*"; echo "- $*" >>"$SUMMARY"; }
# stderr, so the message reaches the annotations even when stdout is redirected.
err() { echo "::error title=sweep::$*" >&2; echo "- **FAIL:** $*" >>"$SUMMARY"; }
fail() { err "$@"; exit 2; }

# mask <url>: hide the URL and its password (raw and percent-decoded) in the Actions log.
mask() {
  local url=$1 password
  echo "::add-mask::${url}"
  password=${url#*://}
  password=${password%%@*}
  [[ "$password" == *:* ]] || return 0
  password=${password#*:}
  [[ -n "$password" ]] || return 0
  echo "::add-mask::${password}"
  echo "::add-mask::$(printf '%b' "${password//%/\\x}")"
}

# role_of <url>: the user name of the URL, empty when it names none.
role_of() {
  local rest=${1#*://}
  [[ "$rest" == *@* ]] || return 0
  rest=${rest%%@*}
  printf '%s\n' "${rest%%:*}"
}

# exception_of <log>: the type of the last exception in a Python traceback, without its message.
exception_of() {
  local name
  name=$(grep -E '^[A-Za-z_][A-Za-z0-9_.]*(:|$)' "$1" | tail -n 1 | cut -d: -f1 || true)
  printf '%s\n' "${name:-unknown error}"
}

check_inputs() {
  local url=${DBX_DATABASE_URL:-} role
  [[ -n "$url" ]] \
    || fail "DBX_DATABASE_URL is not set in the production environment (the pooled URL of dbx_app)"
  mask "$url"
  role=$(role_of "$url")
  case "$role" in
    "") fail "DBX_DATABASE_URL names no role; it must be the pooled URL of dbx_app" ;;
    dbx_migrator | neondb_owner)
      fail "DBX_DATABASE_URL uses $role; the sweep runs as the DML role dbx_app" ;;
  esac
  [[ -n "${DBX_STORAGE_ACCESS_KEY_ID:-}" && -n "${DBX_STORAGE_SECRET_ACCESS_KEY:-}" ]] \
    || fail "the R2 key is not set (BACKUP_R2_ACCESS_KEY_ID / BACKUP_R2_SECRET_ACCESS_KEY)"
  echo "::add-mask::${DBX_STORAGE_SECRET_ACCESS_KEY}"
  [[ -n "${DBX_STORAGE_ENDPOINT_URL:-}" && -n "${DBX_STORAGE_BUCKET:-}" ]] \
    || fail "DBX_STORAGE_ENDPOINT_URL and DBX_STORAGE_BUCKET must be set by the workflow"
}

main() {
  check_inputs
  # Settings also read these fallback names; only the DBX_* values above may reach the job.
  unset DATABASE_URL R2_ACCESS_KEY_ID R2_SECRET_ACCESS_KEY

  trap 'rm -f "$LOG"' EXIT
  local code=0 counts config
  uv run --frozen --no-dev python -m dbx.jobs.sweep_uploads >"$LOG" 2>&1 || code=$?

  counts=$(grep -oE 'sweep done: [a-z0-9= ]+$' "$LOG" | tail -n 1 || true)
  config=$(grep -oE 'sweep not run: .*$' "$LOG" | tail -n 1 || true)
  echo "sweep exit code: $code"
  grep -E '^  File "' "$LOG" || true

  case "$code" in
    0) note "${counts:-sweep done}" ;;
    1)
      if [[ -n "$counts" ]]; then
        err "$counts: some uploads failed; they are retried next run"
      else
        err "the sweep crashed with $(exception_of "$LOG") (see the traceback frames in the log)"
      fi
      ;;
    2) err "${config:-sweep not run}: configuration error" ;;
    *) err "the sweep exited with code $code: $(exception_of "$LOG")" ;;
  esac
  return "$code"
}

main "$@"
