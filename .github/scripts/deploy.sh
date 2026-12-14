#!/usr/bin/env bash
# Production deploy (ADR-007, DRO-20). Called only by .github/workflows/deploy.yml in the
# GitHub Environment `production`, one workflow step per phase, so each secret is present
# only in the step that needs it:
#
#   deploy.sh build    vercel pull + vercel build --prod (one artifact), with guards
#   deploy.sh migrate  make be-migrate as the DDL role (DATABASE_URL_MIGRATIONS, direct URL)
#   deploy.sh release  staged deploy (--skip-domain) -> smoke -> promote -> verify the domain
#                      -> signed-in smoke on the domain -> watch /healthz -> on failure promote
#                      the last known good deployment
#
# The smoke (ADR-007 step 5, DRO-29) has two parts:
#   - Before promote, on the staged URL: /healthz, /readyz and the anonymous browser test of
#     web/e2e/smoke.spec.ts (`make fe-smoke`). A failure blocks promote. Only these requests send
#     the Protection Bypass for Automation, because the staged URL is behind Vercel Authentication.
#   - Right after promote, on the production domain: the signed-in test as the smoke user (sign
#     in, upload through the UI, see the row, delete it) plus the anonymous one
#     (`make fe-smoke-user`). It cannot run on the staged URL: Neon Auth trusted origins and the
#     dbx-prod R2 CORS allow only the production domain, by decision (2026-12-14). A failure
#     rolls back. The domain is public, so this run gets no bypass secret.
# No Playwright trace is kept or uploaded: the repository is public and a trace would hold the
# smoke user's email and tokens. Failures show in the job summary and as annotations (the
# Playwright `github` reporter).
#
# Rollback uses `vercel promote <last good dpl>`, never `vercel rollback`: Hobby refuses to roll
# back more than one step, and after promote-based releases `vercel rollback` stays put (DRO-12).
# The last good id is read from GitHub Deployments this script records (task deploy:vercel,
# payload.vercel_deployment_id), so it is never guessed. A rollback target is used only if
# valid_target accepts it: a dpl_ id of a READY production deployment of this Vercel project.
#
# Never print VERCEL_TOKEN, the database URL, the bypass secret or the smoke user's credentials.
# Results go to the job summary and to annotations (cloud agents cannot read Actions logs, only annotations).
set -euo pipefail

API=${VERCEL_API:-https://api.vercel.com}
TASK=deploy:vercel
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
TMP=${RUNNER_TEMP:-$(mktemp -d)}
DPL_RE='^dpl_[A-Za-z0-9]+$'
BOT='github-actions[bot]'
POLL_SECONDS=${POLL_SECONDS:-2}

note() { echo "::notice title=deploy::$*"; echo "- $*" >>"$SUMMARY"; }
err() { echo "::error title=deploy::$*"; echo "- **FAIL:** $*" >>"$SUMMARY"; }
fail() { err "$@"; exit 1; }
vc() { vercel --token "$VERCEL_TOKEN" "$@"; }

# ---------------------------------------------------------------- build
build() {
  : "${VERCEL_TOKEN:?}" "${VERCEL_ORG_ID:?}" "${VERCEL_PROJECT_ID:?}"
  # `vercel pull` writes the production env values to .vercel/.env*; the build is their only
  # reader, so they never outlive this phase, whatever its outcome.
  trap 'rm -f .vercel/.env*' EXIT
  vc pull --yes --environment=production >/dev/null
  # vercel.json runs scripts/deploy/preview-migrate.sh first; it must skip on production,
  # where migrations run in the `migrate` phase with the DDL role.
  export VERCEL_ENV=production
  if ! vc build --prod --yes >"$TMP/build.log" 2>&1; then
    tail -n 40 "$TMP/build.log"
    fail "vercel build --prod failed (log tail above)"
  fi
  grep -q 'preview-migrate: skipped (VERCEL_ENV=production' "$TMP/build.log" \
    || fail "the build did not report preview-migrate as skipped for production"
  [[ -f .vercel/output/static/index.html ]] || fail "SPA missing from .vercel/output/static"
  local want runtime
  want="python$(cat .python-version)"
  runtime=$(jq -rs 'map(.runtime) | unique | join(",")' .vercel/output/functions/*.func/.vc-config.json)
  [[ "$runtime" == "$want" ]] || fail "function runtime is $runtime, want $want (.python-version)"
  note "built once: function runtime $runtime"
}

# ---------------------------------------------------------------- migrate
migrate() {
  local url=${DATABASE_URL_MIGRATIONS:-}
  [[ -n "$url" ]] || fail "DATABASE_URL_MIGRATIONS is not set in the production environment"
  [[ "$url" != *-pooler.* ]] || fail "DATABASE_URL_MIGRATIONS is a pooler host; Alembic needs the direct URL"
  unset DATABASE_URL_MIGRATIONS
  export DBX_MIGRATIONS_DATABASE_URL="$url" DBX_ENVIRONMENT=production UV_LOCKED=1 UV_NO_DEV=1
  make be-migrate || fail "migrations failed; nothing was deployed"
  note "migrations applied (alembic upgrade head)"
}

# ---------------------------------------------------------------- release
# Vercel deployment (JSON) behind a deployment id, a deployment host or the production domain.
vercel_deployment() {
  curl -fsS -H "Authorization: Bearer $VERCEL_TOKEN" \
    "$API/v13/deployments/$1?teamId=$VERCEL_ORG_ID"
}
dpl_of() { vercel_deployment "$1" | jq -r '.id // empty'; }
# The id the production domain serves, or nothing if it is not a well-formed dpl_ id.
serving() {
  local id
  id=$(dpl_of "$PROD_DOMAIN" 2>/dev/null) || true
  [[ "$id" =~ $DPL_RE ]] && printf '%s\n' "$id"
  return 0
}

# A rollback target must be a dpl_ id (checked before it reaches any command line) of a READY
# production deployment of this project.
valid_target() {
  [[ "$1" =~ $DPL_RE ]] || return 1
  vercel_deployment "$1" 2>/dev/null | jq -e --arg project "$VERCEL_PROJECT_ID" \
    '.projectId == $project and .target == "production" and .readyState == "READY"' >/dev/null
}

wait_serving() {
  local i
  for ((i = 0; i < ${PROMOTE_WAIT_TRIES:-60}; i++)); do
    [[ "$(serving)" == "$1" ]] && return 0
    sleep "$POLL_SECONDS"
  done
  return 1
}

retry() {
  local i
  for i in 1 2 3; do
    "$@" && return 0
    [[ $i -lt 3 ]] && sleep "$POLL_SECONDS"
  done
  return 1
}

# GET on the staged deployment, which sits behind Vercel Authentication.
staged_get() {
  if [[ -n "${VERCEL_AUTOMATION_BYPASS_SECRET:-}" ]]; then
    curl -fsS -H "x-vercel-protection-bypass: $VERCEL_AUTOMATION_BYPASS_SECRET" "$1$2"
  else
    # No global --no-color: `vercel curl` forwards it to curl, which rejects it (DRO-12).
    vc curl "$2" --deployment "$1" --yes -- --fail --silent --show-error
  fi
}

# The same GET without --fail, so a 503 still yields its body; used only to explain a failure.
staged_peek() {
  if [[ -n "${VERCEL_AUTOMATION_BYPASS_SECRET:-}" ]]; then
    curl -sS -H "x-vercel-protection-bypass: $VERCEL_AUTOMATION_BYPASS_SECRET" "$1$2"
  else
    vc curl "$2" --deployment "$1" --yes -- --silent --show-error
  fi
}

# "name=ok, name=reason, ..." from a /readyz body (200 or the 503 problem). Only check names and
# reasons: the app already reduces reasons to an error type or code (no hosts, users or keys);
# the character filter and length cap keep anything else out of the annotations.
readyz_checks() {
  jq -r '[.checks[]? | "\(.name)=\(if .ok then "ok" else (.reason // "not ok") end)"]
    | join(", ")' 2>/dev/null | tr -cd 'A-Za-z0-9 =,_.-' | cut -c1-200
}

is_ok() { jq -e '.status == "ok"' >/dev/null 2>&1; }
staged_ok() { staged_get "$1" /api/v1/healthz | is_ok; }
public_ok() {
  curl -fsS "https://$PROD_DOMAIN/api/v1/healthz" | is_ok \
    && curl -fsS -H 'accept: text/html' "https://$PROD_DOMAIN/" | grep -q 'id="root"'
}

# Which browser smokes can run. In GitHub Actions every input is required, so a missing secret
# fails the release before anything is promoted; elsewhere (local runs, the fake-CLI tests) a
# smoke whose input is missing is skipped with a note.
smoke_inputs() {
  SMOKE_STAGED=1 SMOKE_SIGNED_IN=1
  local ci=0
  [[ "${GITHUB_ACTIONS:-}" == true ]] && ci=1
  if [[ -z "${VERCEL_AUTOMATION_BYPASS_SECRET:-}" ]]; then
    ((ci)) && fail "VERCEL_AUTOMATION_BYPASS_SECRET is not set: the browser cannot open the staged deployment; production unchanged"
    SMOKE_STAGED=0
    note "anonymous browser smoke will be skipped on staged: no bypass secret (not in GitHub Actions)"
  fi
  if [[ -z "${SMOKE_USER_EMAIL:-}" || -z "${SMOKE_USER_PASSWORD:-}" ]]; then
    ((ci)) && fail "SMOKE_USER_EMAIL or SMOKE_USER_PASSWORD is not set in the production environment; production unchanged"
    SMOKE_SIGNED_IN=0
    note "signed-in browser smoke will be skipped on the domain: no smoke user (not in GitHub Actions)"
  fi
  return 0
}

# The anonymous browser test against the staged URL $1, with the bypass secret, and without the
# smoke user's credentials (it never needs them).
staged_browser_smoke() {
  ((SMOKE_STAGED)) || return 0
  # Output streams to the log; the Playwright `github` reporter turns failures into annotations.
  if env -u SMOKE_USER_EMAIL -u SMOKE_USER_PASSWORD E2E_BASE_URL="$1" make fe-smoke; then
    note "anonymous browser smoke passed on staged: the SPA loads and sends a visitor to the sign-in form"
    return 0
  fi
  err "anonymous browser smoke failed on staged (see the Playwright annotations of this step)"
  return 1
}

# The signed-in (and anonymous) browser test against the production domain, as the smoke user.
# The domain is public: the bypass secret is not passed.
domain_browser_smoke() {
  ((SMOKE_SIGNED_IN)) || return 0
  # The only command that gets the smoke user: release() stopped exporting it.
  if SMOKE_USER_EMAIL="${SMOKE_USER_EMAIL:-}" SMOKE_USER_PASSWORD="${SMOKE_USER_PASSWORD:-}" \
    env -u VERCEL_AUTOMATION_BYPASS_SECRET E2E_BASE_URL="https://$PROD_DOMAIN" make fe-smoke-user; then
    note "signed-in browser smoke passed on https://$PROD_DOMAIN: signed in, uploaded, listed and deleted a file"
    return 0
  fi
  err "signed-in browser smoke failed on https://$PROD_DOMAIN (see the Playwright annotations of this step)"
  return 1
}

gh_create() {
  jq -n --arg ref "$GITHUB_SHA" --arg task "$TASK" --arg dpl "$1" --arg url "$2" '{
      ref: $ref, task: $task, environment: "production", production_environment: true,
      transient_environment: false, auto_merge: false, required_contexts: [],
      description: "Vercel \($dpl)", payload: {vercel_deployment_id: $dpl, vercel_url: $url}}' \
    | gh api "repos/$GITHUB_REPOSITORY/deployments" --input - --jq .id
}

gh_status() {
  gh api "repos/$GITHUB_REPOSITORY/deployments/$GH_DEPLOYMENT/statuses" \
    -f state="$1" -f description="$2" -f environment_url="https://$PROD_DOMAIN" \
    -f log_url="$RUN_URL" >/dev/null
}

# Vercel id of the newest deployment this workflow recorded (created by $BOT) whose latest
# status is success and whose id passes valid_target. Invalid candidates are skipped.
last_good() {
  local repo="repos/$GITHUB_REPOSITORY" id dpl
  for id in $(gh api "$repo/deployments?environment=production&task=$TASK&per_page=30" \
    --jq ".[] | select(.creator.login == \"$BOT\") | .id"); do
    [[ "$id" =~ ^[0-9]+$ && "$id" != "$GH_DEPLOYMENT" ]] || continue
    [[ "$(gh api "$repo/deployments/$id/statuses?per_page=1" --jq '.[0].state // ""')" == success ]] \
      || continue
    dpl=$(gh api "$repo/deployments/$id" --jq '.payload.vercel_deployment_id // ""') || continue
    if valid_target "$dpl"; then
      printf '%s\n' "$dpl"
      return 0
    fi
    # stderr: stdout is the result. The rejected value itself is never printed.
    note "skipped GitHub Deployment $id: its Vercel id is not a READY production deployment of this project" >&2
  done
}

rollback() {
  if [[ -z "$GOOD" ]]; then
    err "no validated last known good deployment to roll back to; refusing to roll back; production may serve $DPL"
    return 1
  fi
  if ! valid_target "$GOOD"; then
    err "the rollback target is no longer a READY production deployment of this project; refusing to promote it; production may serve $DPL"
    return 1
  fi
  if vc promote "$GOOD" --yes --timeout 3m >"$TMP/rollback.log" 2>&1 && wait_serving "$GOOD"; then
    note "rolled back: production serves $GOOD again (vercel promote)"
    return 0
  fi
  err "ROLLBACK FAILED: vercel promote $GOOD did not take effect; production serves $(serving)"
  return 1
}

# Runs on every exit once the GitHub Deployment exists: success is set explicitly at the end;
# anything else is a failure, rolled back if traffic already moved.
finish() {
  local rc=$?
  [[ "$DONE" == 1 ]] && return 0
  local what="failed before promote; production unchanged"
  if [[ "$PROMOTED" == 1 ]]; then
    what="rolled back to $GOOD"
    rollback || what="rollback FAILED"
  fi
  gh_status failure "$DPL: $what" || err "could not record the failure status"
  exit $((rc == 0 ? 1 : rc))
}

release() {
  : "${VERCEL_TOKEN:?}" "${VERCEL_ORG_ID:?}" "${VERCEL_PROJECT_ID:?}" "${PROD_DOMAIN:?}"
  : "${GH_TOKEN:?}" "${GITHUB_REPOSITORY:?}" "${GITHUB_SHA:?}"
  RUN_URL="${GITHUB_SERVER_URL:-https://github.com}/$GITHUB_REPOSITORY/actions/runs/${GITHUB_RUN_ID:-0}"
  DONE=0 PROMOTED=0 GOOD="" GH_DEPLOYMENT="" DPL=""
  # The smoke user's credentials stay shell variables but are no longer exported, so vercel,
  # curl, gh and the staged smoke never inherit them; domain_browser_smoke passes them to
  # `make fe-smoke-user` alone.
  export -n SMOKE_USER_EMAIL SMOKE_USER_PASSWORD

  local url
  url=$(vc deploy --prebuilt --prod --skip-domain --yes 2>"$TMP/deploy.log" | tail -n1) \
    || { tail -n 20 "$TMP/deploy.log"; fail "vercel deploy failed; production unchanged"; }
  DPL=$(dpl_of "${url#https://}") || true
  [[ "$DPL" == dpl_* ]] || fail "could not read the deployment id of the staged deployment"
  GH_DEPLOYMENT=$(gh_create "$DPL" "$url") || fail "could not create the GitHub Deployment"
  trap finish EXIT
  gh_status in_progress "staged $DPL"
  note "staged $DPL with no traffic; production still serves $(serving)"
  smoke_inputs

  retry staged_ok "$url" || fail "smoke: /api/v1/healthz failed on staged $DPL; production unchanged"
  local ready checks
  if ready=$(retry staged_get "$url" /api/v1/readyz 2>/dev/null); then
    checks=$(readyz_checks <<<"$ready") || checks=""
    note "staged /readyz: ready${checks:+ ($checks)}"
  else
    checks=$(staged_peek "$url" /api/v1/readyz 2>/dev/null | readyz_checks) || checks=""
    fail "smoke: /api/v1/readyz is not ready on staged $DPL (${checks:-no checks in the response}); production unchanged"
  fi
  staged_browser_smoke "$url" || fail "smoke: the anonymous browser test failed on staged $DPL; production unchanged"

  GOOD=$(last_good) || GOOD=""
  if [[ -z "$GOOD" ]]; then
    GOOD=$(serving)
    valid_target "$GOOD" || GOOD=""
    if [[ -n "$GOOD" ]]; then
      note "no valid successful GitHub Deployment; rollback target is the current one: $GOOD"
    else
      note "no valid rollback target (no recorded or current production deployment passed validation); a failed release will not be rolled back"
    fi
  fi
  PROMOTED=1
  vc promote "$DPL" --yes --timeout 3m >"$TMP/promote.log" 2>&1 || fail "vercel promote $DPL failed"
  wait_serving "$DPL" || fail "the production domain does not serve $DPL after promote"
  note "promoted $DPL (last known good: ${GOOD:-none})"
  domain_browser_smoke \
    || fail "smoke: sign-in and upload failed on https://$PROD_DOMAIN after promote; rolling back"

  local end=$((SECONDS + ${WATCH_SECONDS:-600}))
  while :; do
    retry public_ok || fail "post-deploy check of https://$PROD_DOMAIN failed"
    ((SECONDS < end)) || break
    sleep "${WATCH_INTERVAL:-30}"
  done
  [[ "$(serving)" == "$DPL" ]] || fail "production stopped serving $DPL during the watch"

  DONE=1
  gh_status success "production serves $DPL"
  note "released $DPL to https://$PROD_DOMAIN"
}

case "${1:-}" in
  build | migrate | release) "$1" ;;
  *) echo "usage: $0 build|migrate|release" >&2; exit 2 ;;
esac
