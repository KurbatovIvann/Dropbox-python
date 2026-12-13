#!/usr/bin/env bash
# DRO-12 spike: prove staged production deploy, promote and rollback on Vercel Hobby.
# Runs only from .github/workflows/deploy-spike.yml in the `production` environment.
# Not the real deploy pipeline (that is phase 1); it records commands, timings and limits.
#
# Sequence: build once -> deploy A, B, C with --skip-domain (no traffic) -> smoke each ->
# promote A, B, C in turn -> `vercel rollback` (one step) -> try two steps back with
# `vercel rollback <A>` and `vercel promote <A>` -> restore C with `vercel promote`.
# Every deploy reuses the same prebuilt output, so the site content never changes.
#
# Needs: VERCEL_TOKEN, VERCEL_ORG_ID, VERCEL_PROJECT_ID, PROD_DOMAIN. Never echo the token.
set -euo pipefail

: "${VERCEL_TOKEN:?}" "${VERCEL_ORG_ID:?}" "${VERCEL_PROJECT_ID:?}" "${PROD_DOMAIN:?}"
VC=(vercel --token "$VERCEL_TOKEN" --no-color)
API=https://api.vercel.com
RESULTS=${RESULTS:-$RUNNER_TEMP/spike-results.md}
: >"$RESULTS"

log() { printf '%s\n' "$*" | tee -a "$RESULTS"; }
now() { date +%s.%N; }
secs() { awk -v a="$1" -v b="$2" 'BEGIN{printf "%.1f", b-a}'; }

# Deployment id that the production domain serves right now (REST, read-only).
current_prod() {
  curl -fsS -H "Authorization: Bearer $VERCEL_TOKEN" \
    "$API/v13/deployments/$PROD_DOMAIN?teamId=$VERCEL_ORG_ID" 2>/dev/null | jq -r '.id // "none"' \
    || echo none
}

# Wait until the production domain serves $1 (promotion is a routing change).
wait_prod() {
  local want=$1 t0 got
  t0=$(now)
  for _ in $(seq 1 60); do
    got=$(current_prod || echo none)
    [[ "$got" == "$want" ]] && { echo "$(secs "$t0" "$(now)")"; return 0; }
    sleep 2
  done
  echo "timeout(got=$got)"
  return 1
}

# Public check of the production domain: API JSON and SPA HTML.
check_public() {
  local api spa
  api=$(curl -fsS "https://$PROD_DOMAIN/api/v1/healthz" || echo FAIL)
  spa=$(curl -fsS -H 'accept: text/html' "https://$PROD_DOMAIN/" | grep -c 'id="root"' || true)
  log "  - public https://$PROD_DOMAIN/api/v1/healthz → \`$api\`; SPA root div found: $spa"
}

deploy() {
  local name=$1 t0 url id
  t0=$(now)
  url=$("${VC[@]}" deploy --prebuilt --prod --skip-domain --yes 2>"$RUNNER_TEMP/deploy-$name.log" | tail -n1)
  id=$(curl -fsS -H "Authorization: Bearer $VERCEL_TOKEN" \
    "$API/v13/deployments/${url#https://}?teamId=$VERCEL_ORG_ID" | jq -r .id)
  log "- deploy $name: \`vercel deploy --prebuilt --prod --skip-domain\` → $id ($url) in $(secs "$t0" "$(now)")s"
  log "  - production domain still serves: $(current_prod)"
  # Staged deployment URLs sit behind Vercel Authentication; `vercel curl` bypasses it with the token.
  local hz spa
  hz=$("${VC[@]}" curl /api/v1/healthz --deployment "$url" --yes 2>"$RUNNER_TEMP/curl-$name.log" \
    || { echo "FAIL: $(tail -n2 "$RUNNER_TEMP/curl-$name.log" | tr '\n' ' ')"; })
  spa=$("${VC[@]}" curl / --deployment "$url" --yes -- --header 'accept: text/html' 2>/dev/null \
    | grep -c 'id="root"' || true)
  log "  - smoke via \`vercel curl\`: /api/v1/healthz → \`$hz\`; SPA root div found: $spa"
  printf -v "DEP_$name" '%s' "$id"
}

promote() {
  local id=$1 t0 rc=0
  t0=$(now)
  "${VC[@]}" promote "$id" --yes --timeout 3m >"$RUNNER_TEMP/promote.log" 2>&1 || rc=$?
  log "- \`vercel promote $id\` exit $rc in $(secs "$t0" "$(now)")s; domain switched after $(wait_prod "$id" || true)s"
  [[ $rc -eq 0 ]] || sed 's/^/    /' "$RUNNER_TEMP/promote.log" | tail -n5 | tee -a "$RESULTS"
  return $rc
}

log "## DRO-12 spike run $(date -u +%FT%TZ), vercel $("${VC[@]}" --version 2>/dev/null | tail -n1)"
log "- production domain before the run serves: $(current_prod)"

t0=$(now)
"${VC[@]}" pull --yes --environment=production >/dev/null
log "- \`vercel pull --environment=production\` in $(secs "$t0" "$(now)")s"

t0=$(now)
"${VC[@]}" build --prod --yes >"$RUNNER_TEMP/build.log" 2>&1 || { tail -n40 "$RUNNER_TEMP/build.log"; exit 1; }
log "- \`vercel build --prod\` in $(secs "$t0" "$(now)")s"
test -f .vercel/output/static/index.html || { log "- FAIL: SPA not promoted to static output"; exit 1; }
log "  - static files on CDN: $(find .vercel/output/static -type f | wc -l); function: $(ls .vercel/output/functions)"
runtime=$(jq -r .runtime .vercel/output/functions/*.func/.vc-config.json)
want="python$(cat .python-version)"
log "  - function runtime: $runtime (want $want)"
[[ "$runtime" == "$want" ]] || { log "- FAIL: runtime does not match .python-version"; exit 1; }

deploy A
deploy B
deploy C

promote "$DEP_A"; check_public
promote "$DEP_B"
promote "$DEP_C"; check_public

# One step back: the documented Instant Rollback.
t0=$(now); rc=0
"${VC[@]}" rollback --yes --timeout 3m >"$RUNNER_TEMP/rb1.log" 2>&1 || rc=$?
log "- \`vercel rollback\` (no argument) exit $rc in $(secs "$t0" "$(now)")s; domain switched to B after $(wait_prod "$DEP_B" || true)s; now serves $(current_prod)"
sed 's/^/    /' "$RUNNER_TEMP/rb1.log" | tail -n5 | tee -a "$RESULTS"
check_public

# Two steps back with rollback: Hobby is documented to refuse this.
t0=$(now); rc=0
"${VC[@]}" rollback "$DEP_A" --yes --timeout 3m >"$RUNNER_TEMP/rb2.log" 2>&1 || rc=$?
log "- \`vercel rollback $DEP_A\` (two steps back) exit $rc in $(secs "$t0" "$(now)")s; domain serves $(current_prod)"
sed 's/^/    /' "$RUNNER_TEMP/rb2.log" | tail -n5 | tee -a "$RESULTS"

# Two steps back with promote: the candidate fallback for the real workflow.
promote "$DEP_A" || true
check_public

# Leave production on the newest deploy, with domain auto-assignment restored.
promote "$DEP_C"
"${VC[@]}" promote status 2>&1 | tail -n5 | sed 's/^/    /' | tee -a "$RESULTS" || true
log "- final: production domain serves $(current_prod) (expected C=$DEP_C)"
