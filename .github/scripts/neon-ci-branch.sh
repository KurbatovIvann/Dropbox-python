#!/usr/bin/env bash
# Temporary Neon branch for the CI migration check (DRO-51, workflow migrations-neon.yml).
#
#   neon-ci-branch.sh create <name>        branch from $NEON_SEED_BRANCH with its own compute and
#                                          an expiry; prints branch_id=<id> to $GITHUB_OUTPUT
#   neon-ci-branch.sh url <branch_id> <file>
#                                          masks, then writes the direct (non-pooled) URL of role
#                                          $NEON_ROLE on that branch to <file> (mode 600)
#   neon-ci-branch.sh verify-head          fails unless `alembic current` is the single head
#   neon-ci-branch.sh delete <name>        deletes the branch with that exact name, if any
#
# Needs NEON_API_KEY and NEON_PROJECT_ID (except verify-head). Only names under `ci/` are ever
# created or deleted. Never prints a connection string or password: the URL goes to a file,
# and both the URL and the password are masked in the Actions log before anything else runs.
set -euo pipefail

API="${NEON_API_URL:-https://console.neon.tech/api/v2}"
DATABASE="${NEON_DATABASE:-neondb}"
ROLE="${NEON_ROLE:-dbx_app}"
TTL_HOURS="${NEON_TTL_HOURS:-2}"
WAIT_SECONDS="${NEON_WAIT_SECONDS:-180}"

die() {
  echo "::error title=neon-ci-branch::$*" >&2
  exit 1
}

need_api() {
  [[ -n "${NEON_API_KEY:-}" ]] || die "NEON_API_KEY is not set (fork PRs get no secrets)"
  [[ -n "${NEON_PROJECT_ID:-}" ]] || die "NEON_PROJECT_ID is not set"
}

check_name() {
  [[ "$1" =~ ^ci/[A-Za-z0-9._-]+$ ]] || die "refusing branch name '$1': only ci/<name> is allowed"
}

# neon <method> <path> [curl args...]: JSON body on stdout; on HTTP error, Neon's message only.
neon() {
  local method=$1 path=$2 body status
  shift 2
  body=$(mktemp)
  status=$(curl -sS -o "$body" -w '%{http_code}' -X "$method" \
    -H "Authorization: Bearer ${NEON_API_KEY}" -H "Accept: application/json" \
    "$@" "${API}/projects/${NEON_PROJECT_ID}${path}") || { rm -f "$body"; die "$method $path: request failed"; }
  if [[ "$status" != 2* ]]; then
    local msg
    msg=$(jq -r '.message // empty' "$body" 2>/dev/null || true)
    rm -f "$body"
    die "$method $path: HTTP $status ${msg}"
  fi
  cat "$body"
  rm -f "$body"
}

wait_operations() {
  local ids=$1 id status deadline=$((SECONDS + WAIT_SECONDS))
  for id in $ids; do
    while :; do
      status=$(neon GET "/operations/${id}" | jq -r '.operation.status')
      case "$status" in
        finished | skipped) break ;;
        failed | error | cancelled) die "Neon operation ${id} ended with status ${status}" ;;
      esac
      ((SECONDS < deadline)) || die "Neon operation ${id} still ${status} after ${WAIT_SECONDS}s"
      sleep 2
    done
  done
}

# resolve_branch <id or name>: a br-... id as is; otherwise the id of the branch with that
# exact name (the repo variable NEON_SEED_BRANCH may hold either).
resolve_branch() {
  local ref=$1 id
  if [[ "$ref" =~ ^br-[a-z0-9-]+$ ]]; then
    echo "$ref"
    return 0
  fi
  id=$(neon GET /branches --get --data-urlencode "search=${ref}" \
    | jq -r --arg n "$ref" '[.branches[] | select(.name == $n) | .id] | first // empty')
  [[ -n "$id" ]] || die "no Neon branch named '${ref}'"
  echo "$id"
}

cmd_create() {
  local name=$1 parent expires payload resp id
  need_api
  check_name "$name"
  [[ -n "${NEON_SEED_BRANCH:-}" ]] || die "NEON_SEED_BRANCH is not set"
  parent=$(resolve_branch "$NEON_SEED_BRANCH")
  expires=$(date -u -d "+${TTL_HOURS} hours" +%Y-%m-%dT%H:%M:%SZ)
  payload=$(jq -cn --arg name "$name" --arg parent "$parent" --arg exp "$expires" \
    '{branch: {name: $name, parent_id: $parent, expires_at: $exp}, endpoints: [{type: "read_write"}]}')
  resp=$(neon POST /branches -H "Content-Type: application/json" --data "$payload")
  id=$(jq -r '.branch.id // empty' <<<"$resp")
  [[ -n "$id" ]] || die "Neon did not return a branch id"
  echo "Created Neon branch ${name} (${id}) from ${NEON_SEED_BRANCH} (${parent}), expires ${expires}"
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    echo "branch_id=${id}" >>"$GITHUB_OUTPUT"
  fi
  wait_operations "$(jq -r '.operations[]?.id' <<<"$resp")"
  echo "Branch ${id} is ready"
}

cmd_url() {
  local id=$1 file=$2 uri password
  need_api
  [[ "$id" =~ ^br-[a-z0-9-]+$ ]] || die "not a Neon branch id: '$id'"
  uri=$(neon GET /connection_uri --get --data-urlencode "branch_id=${id}" \
    --data-urlencode "database_name=${DATABASE}" --data-urlencode "role_name=${ROLE}" \
    --data-urlencode "pooled=false" | jq -r '.uri // empty')
  [[ -n "$uri" ]] || die "Neon returned no connection URI for role ${ROLE}"
  # Mask first, so nothing below can leak the secret into the log.
  password=${uri#*://}
  password=${password%%@*}
  password=${password#*:}
  echo "::add-mask::${uri}"
  if [[ -n "$password" && "$password" != "$uri" ]]; then
    echo "::add-mask::${password}"
    echo "::add-mask::$(printf '%b' "${password//%/\\x}")"
  fi
  local host=${uri#*@}
  host=${host%%[/?]*}
  [[ "$host" != *-pooler.* ]] || die "Neon returned a pooler host; Alembic needs the direct URL"
  (umask 077 && printf '%s' "$uri" >"$file")
  echo "Wrote the direct URL for role ${ROLE} on ${id} to ${file}"
}

cmd_verify_head() {
  local current heads
  current=$(uv run alembic current | awk '{print $1}' | sort -u)
  heads=$(uv run alembic heads | awk '{print $1}' | sort -u)
  [[ -n "$heads" ]] || die "alembic heads returned nothing"
  [[ $(wc -l <<<"$heads") -eq 1 ]] || die "more than one Alembic head: $(tr "\n" " " <<<"$heads")"
  [[ "$current" == "$heads" ]] || die "database is at '${current:-<none>}', head is '${heads}'"
  echo "Database is at head ${heads}"
}

cmd_delete() {
  local name=$1 ids id
  need_api
  check_name "$name"
  ids=$(neon GET /branches --get --data-urlencode "search=${name}" \
    | jq -r --arg n "$name" '.branches[] | select(.name == $n) | .id')
  if [[ -z "$ids" ]]; then
    echo "No Neon branch named ${name}; nothing to delete"
    return 0
  fi
  for id in $ids; do
    neon DELETE "/branches/${id}" >/dev/null
    echo "Deleted Neon branch ${name} (${id})"
  done
}

case "${1:-}" in
  create) [[ $# -eq 2 ]] || die "usage: $0 create <name>"; cmd_create "$2" ;;
  url) [[ $# -eq 3 ]] || die "usage: $0 url <branch_id> <file>"; cmd_url "$2" "$3" ;;
  verify-head) cmd_verify_head ;;
  delete) [[ $# -eq 2 ]] || die "usage: $0 delete <name>"; cmd_delete "$2" ;;
  *) die "usage: $0 create|url|verify-head|delete ..." ;;
esac
