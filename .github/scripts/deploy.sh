#!/usr/bin/env bash
# Production deploy (ADR-007, DRO-20). Called only by .github/workflows/deploy.yml in the
# GitHub Environment `production`, one workflow step per phase, so each secret is present
# only in the step that needs it:
#
#   deploy.sh build    vercel pull + vercel build --prod (one artifact), with guards
#   deploy.sh migrate  make be-migrate as the DDL role (DATABASE_URL_MIGRATIONS, direct URL)
#   deploy.sh release  staged deploy (--skip-domain) -> smoke -> promote -> verify the domain
#                      -> watch /healthz -> on failure promote the last known good deployment
#
# Rollback uses `vercel promote <last good dpl>`, never `vercel rollback`: Hobby refuses to roll
# back more than one step, and after promote-based releases `vercel rollback` stays put (DRO-12).
# The last good id is read from GitHub Deployments this script records (task deploy:vercel,
# payload.vercel_deployment_id), so it is never guessed.
#
# Never print VERCEL_TOKEN or the database URL. Results go to the job summary and to
# annotations (cloud agents cannot read Actions logs, only annotations).
set -euo pipefail

API=${VERCEL_API:-https://api.vercel.com}
TASK=deploy:vercel
SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
TMP=${RUNNER_TEMP:-$(mktemp -d)}
POLL_SECONDS=${POLL_SECONDS:-2}

note() { echo "::notice title=deploy::$*"; echo "- $*" >>"$SUMMARY"; }
err() { echo "::error title=deploy::$*"; echo "- **FAIL:** $*" >>"$SUMMARY"; }
fail() { err "$@"; exit 1; }
vc() { vercel --token "$VERCEL_TOKEN" "$@"; }

# ---------------------------------------------------------------- build
build() {
  : "${VERCEL_TOKEN:?}" "${VERCEL_ORG_ID:?}" "${VERCEL_PROJECT_ID:?}"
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
# Vercel deployment id behind a deployment host or the production domain.
dpl_of() {
  curl -fsS -H "Authorization: Bearer $VERCEL_TOKEN" \
    "$API/v13/deployments/$1?teamId=$VERCEL_ORG_ID" | jq -r '.id // empty'
}
serving() { dpl_of "$PROD_DOMAIN" 2>/dev/null || true; }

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

is_ok() { jq -e '.status == "ok"' >/dev/null 2>&1; }
staged_ok() { staged_get "$1" /api/v1/healthz | is_ok; }
public_ok() {
  curl -fsS "https://$PROD_DOMAIN/api/v1/healthz" | is_ok \
    && curl -fsS -H 'accept: text/html' "https://$PROD_DOMAIN/" | grep -q 'id="root"'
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

# Vercel id of the newest deployment this workflow recorded whose latest status is success.
last_good() {
  local repo="repos/$GITHUB_REPOSITORY" id
  for id in $(gh api "$repo/deployments?environment=production&task=$TASK&per_page=30" --jq '.[].id'); do
    [[ "$id" == "$GH_DEPLOYMENT" ]] && continue
    if [[ "$(gh api "$repo/deployments/$id/statuses?per_page=1" --jq '.[0].state // ""')" == success ]]; then
      gh api "$repo/deployments/$id" --jq '.payload.vercel_deployment_id // ""'
      return 0
    fi
  done
}

rollback() {
  if [[ -z "$GOOD" ]]; then
    err "no last known good deployment to roll back to; production may serve $DPL"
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

  local url
  url=$(vc deploy --prebuilt --prod --skip-domain --yes 2>"$TMP/deploy.log" | tail -n1) \
    || { tail -n 20 "$TMP/deploy.log"; fail "vercel deploy failed; production unchanged"; }
  DPL=$(dpl_of "${url#https://}") || true
  [[ "$DPL" == dpl_* ]] || fail "could not read the deployment id of the staged deployment"
  GH_DEPLOYMENT=$(gh_create "$DPL" "$url") || fail "could not create the GitHub Deployment"
  trap finish EXIT
  gh_status in_progress "staged $DPL"
  note "staged $DPL with no traffic; production still serves $(serving)"

  retry staged_ok "$url" || fail "smoke: /api/v1/healthz failed on staged $DPL; production unchanged"
  # /readyz is reported, not gating, until the golden-slice config and DRO-29 land.
  if staged_get "$url" /api/v1/readyz >/dev/null 2>&1; then
    note "staged /readyz: ready"
  else
    note "staged /readyz: not ready (reported only, not gating yet)"
  fi

  GOOD=$(last_good) || GOOD=""
  if [[ -z "$GOOD" ]]; then
    GOOD=$(serving)
    note "no successful GitHub Deployment yet; rollback target is the current one: ${GOOD:-none}"
  fi
  PROMOTED=1
  vc promote "$DPL" --yes --timeout 3m >"$TMP/promote.log" 2>&1 || fail "vercel promote $DPL failed"
  wait_serving "$DPL" || fail "the production domain does not serve $DPL after promote"
  note "promoted $DPL (last known good: ${GOOD:-none})"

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
