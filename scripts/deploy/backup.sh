#!/usr/bin/env bash
# Daily production database backup to R2 and its restore rehearsal (ADR-007, DRO-25).
# Called only by .github/workflows/backup.yml in the GitHub Environment `production`, one
# workflow step per phase, so each secret is present only in the step that needs it:
#
#   backup.sh install-client <major>
#                              postgresql-client-<major> from the PGDG apt repository, put first
#                              on PATH for the later steps of the job
#   backup.sh dump             pg_dump --format=custom of production (DATABASE_URL_MIGRATIONS,
#                              direct URL) plus a metadata sidecar: row counts of users and nodes
#                              read in the very snapshot the dump uses, server version, sha256
#   backup.sh upload           upload backups/<date>.dump, then backups/<date>.json, check them,
#                              then delete backups older than BACKUP_KEEP_DAYS (R2 keys only)
#   backup.sh fetch            download the newest backup that has both files; check its sha256
#   backup.sh restore <br-id>  pg_restore the fetched dump into a temporary Neon branch (never
#                              production) and compare the row counts with the metadata
#
# Consistency: `dump` opens one REPEATABLE READ transaction, exports its snapshot, counts the
# rows in it and runs pg_dump --snapshot while that transaction is still open, so the counts are
# exactly the rows in the dump, whatever production writes meanwhile.
#
# Never prints a connection string, password or key: URLs are masked before anything else
# runs and are passed only to libpq tools. Results go to the job summary and to annotations
# (cloud agents cannot read Actions logs, only annotations).
set -euo pipefail

SUMMARY=${GITHUB_STEP_SUMMARY:-/dev/null}
TMP=${RUNNER_TEMP:-$(mktemp -d)}
DUMP="$TMP/backup.dump"
META="$TMP/backup.json"
KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
NEON_API=${NEON_API_URL:-https://console.neon.tech/api/v2}
DATE_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
BRANCH_RE='^br-[a-z0-9-]+$'

note() { echo "::notice title=backup::$*"; echo "- $*" >>"$SUMMARY"; }
# stderr, so a failure inside $(...) still reaches the log and the annotations.
err() { echo "::error title=backup::$*" >&2; echo "- **FAIL:** $*" >>"$SUMMARY"; }
fail() { err "$@"; exit 1; }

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

# host_of <url>: the host, without user info, port, path or query.
host_of() {
  local rest=${1#*://}
  rest=${rest#*@}
  rest=${rest%%[/?]*}
  printf '%s\n' "${rest%%:*}"
}

# PROD_URL := the production URL of the DDL role, masked; it must be direct (pg_dump needs a
# session, not PgBouncer). The variable leaves the environment of every later command.
prod_url() {
  PROD_URL=${DATABASE_URL_MIGRATIONS:-}
  unset DATABASE_URL_MIGRATIONS
  [[ -n "$PROD_URL" ]] || fail "DATABASE_URL_MIGRATIONS is not set in the production environment"
  mask "$PROD_URL"
  [[ "$(host_of "$PROD_URL")" != *-pooler.* ]] \
    || fail "DATABASE_URL_MIGRATIONS is a pooler host; pg_dump needs the direct URL"
}

major_of() { "$1" --version | grep -oE '[0-9]+' | head -n1; }

today() {
  local d=${BACKUP_TODAY:-$(date -u +%F)}
  [[ "$d" =~ $DATE_RE ]] || fail "not a date: '$d'"
  printf '%s\n' "$d"
}

# ---------------------------------------------------------------- R2
need_r2() {
  : "${BACKUP_R2_ACCESS_KEY_ID:?BACKUP_R2_ACCESS_KEY_ID is not set in the production environment}"
  : "${BACKUP_R2_SECRET_ACCESS_KEY:?BACKUP_R2_SECRET_ACCESS_KEY is not set in the production environment}"
  : "${R2_ENDPOINT:?}" "${BACKUP_BUCKET:?}" "${BACKUP_PREFIX:?}"
  [[ "$BACKUP_PREFIX" =~ ^[a-z0-9-]+/$ ]] || fail "BACKUP_PREFIX must look like 'backups/'"
}

# aws against R2. R2 has a single region `auto` and rejects the default CRC checksums of
# recent aws cli versions on some operations, so checksums are sent only when required.
r2() {
  AWS_ACCESS_KEY_ID=$BACKUP_R2_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY=$BACKUP_R2_SECRET_ACCESS_KEY \
    AWS_DEFAULT_REGION=auto AWS_EC2_METADATA_DISABLED=true \
    AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required \
    aws --endpoint-url "$R2_ENDPOINT" "$@"
}

# Keys under the prefix, one per line.
r2_keys() {
  r2 s3api list-objects-v2 --bucket "$BACKUP_BUCKET" --prefix "$BACKUP_PREFIX" --output json \
    | jq -r '.Contents[]?.Key'
}

r2_size() {
  r2 s3api head-object --bucket "$BACKUP_BUCKET" --key "$1" --output json | jq -r '.ContentLength'
}

# Dates (YYYY-MM-DD) that have both <date>.dump and <date>.json, oldest first. Other keys
# under the prefix are ignored and never touched.
complete_dates() {
  local keys
  keys=$(r2_keys) || return 1
  comm -12 \
    <(sed -nE "s#^${BACKUP_PREFIX}([0-9]{4}-[0-9]{2}-[0-9]{2})\\.dump\$#\\1#p" <<<"$keys" | sort -u) \
    <(sed -nE "s#^${BACKUP_PREFIX}([0-9]{4}-[0-9]{2}-[0-9]{2})\\.json\$#\\1#p" <<<"$keys" | sort -u)
}

# ---------------------------------------------------------------- install-client
install_client() {
  local major=$1 codename key=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
  [[ "$major" =~ ^[0-9]+$ ]] || fail "not a Postgres major version: '$major'"
  codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
  sudo install -d "$(dirname "$key")"
  sudo curl -fsSL -o "$key" https://www.postgresql.org/media/keys/ACCC4CF8.asc
  echo "deb [signed-by=$key] https://apt.postgresql.org/pub/repos/apt ${codename}-pgdg main" \
    | sudo tee /etc/apt/sources.list.d/pgdg.list >/dev/null
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    "postgresql-client-$major" >/dev/null
  echo "/usr/lib/postgresql/$major/bin" >>"${GITHUB_PATH:?}"
  note "installed $("/usr/lib/postgresql/$major/bin/pg_dump" --version)"
}

# ---------------------------------------------------------------- dump
dump() {
  local url client date
  prod_url
  url=$PROD_URL
  client=$(major_of pg_dump)
  date=$(today)
  rm -f "$DUMP" "$DUMP.ok" "$TMP/backup.counts" "$META"
  # psql holds the snapshot open while `\!` runs this script's _snapshot-dump phase.
  export DBX_BACKUP_URL="$url" DBX_BACKUP_FILE="$DUMP" DBX_CLIENT_MAJOR="$client"
  export DBX_BACKUP_SH="$0" DBX_COUNTS_FILE="$TMP/backup.counts"
  psql -X -q -v ON_ERROR_STOP=1 --dbname="$url" <<'SQL' || fail "could not open the backup snapshot on production"
BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;
SELECT pg_export_snapshot() AS snapshot,
       current_setting('server_version_num')::int / 10000 AS server_major,
       current_setting('server_version') AS server_version,
       (SELECT count(*) FROM users) AS users,
       (SELECT count(*) FROM nodes) AS nodes
\gset
\setenv DBX_SNAPSHOT :snapshot
\setenv DBX_SERVER_MAJOR :server_major
\setenv DBX_SERVER_VERSION :server_version
\setenv DBX_USERS :users
\setenv DBX_NODES :nodes
\! "$DBX_BACKUP_SH" _snapshot-dump
COMMIT;
SQL
  unset DBX_BACKUP_URL
  [[ -f "$DUMP.ok" && -s "$DUMP" ]] || fail "pg_dump failed; no backup was written"
  local users nodes server_major server_version size sha
  read -r users nodes server_major server_version <"$TMP/backup.counts"
  size=$(stat -c %s "$DUMP")
  sha=$(sha256sum "$DUMP" | cut -d' ' -f1)
  jq -n --arg date "$date" --arg created "$(date -u +%FT%TZ)" --arg server "$server_version" \
    --argjson server_major "$server_major" --argjson client_major "$client" \
    --argjson users "$users" --argjson nodes "$nodes" --argjson size "$size" --arg sha "$sha" \
    --arg commit "${GITHUB_SHA:-}" --arg run "${GITHUB_RUN_ID:-}" '{
      date: $date, created_at: $created, format: "pg_dump custom",
      server_version: $server, server_major: $server_major, pg_dump_major: $client_major,
      counts: {users: $users, nodes: $nodes}, size: $size, sha256: $sha,
      commit: $commit, run_id: $run}' >"$META"
  note "dumped production (Postgres $server_version, pg_dump $client): users=$users nodes=$nodes, $size bytes"
}

# Runs inside the psql session of `dump`, with the snapshot exported and still open.
snapshot_dump() {
  local server=${DBX_SERVER_MAJOR:?} client=${DBX_CLIENT_MAJOR:?}
  if ((server > client)); then
    err "production runs Postgres $server but pg_dump is $client; raise PG_MAJOR in backup.yml"
    return 1
  fi
  pg_dump --format=custom --snapshot="${DBX_SNAPSHOT:?}" --file="${DBX_BACKUP_FILE:?}" \
    --dbname="${DBX_BACKUP_URL:?}" || return 1
  printf '%s %s %s %s\n' "${DBX_USERS:?}" "${DBX_NODES:?}" "$server" "${DBX_SERVER_VERSION:?}" \
    >"${DBX_COUNTS_FILE:?}"
  touch "$DBX_BACKUP_FILE.ok"
}

# ---------------------------------------------------------------- upload + prune
upload() {
  need_r2
  [[ -f "$DUMP" && -f "$META" ]] || fail "no dump to upload (run 'dump' first)"
  local date base size cutoff keys key d removed=0
  date=$(jq -r .date "$META")
  [[ "$date" =~ $DATE_RE ]] || fail "metadata has no valid date"
  base="${BACKUP_PREFIX}${date}"
  # The dump first, the sidecar last: a backup counts only once both exist.
  r2 s3 cp "$DUMP" "s3://$BACKUP_BUCKET/$base.dump" --only-show-errors \
    || fail "upload of $base.dump to R2 failed"
  r2 s3 cp "$META" "s3://$BACKUP_BUCKET/$base.json" --only-show-errors \
    --content-type application/json || fail "upload of $base.json to R2 failed"
  size=$(r2_size "$base.dump") || fail "could not read back $base.dump from R2"
  [[ "$size" == "$(stat -c %s "$DUMP")" ]] || fail "$base.dump in R2 is $size bytes, want $(stat -c %s "$DUMP")"
  note "uploaded $base.dump ($size bytes) and $base.json to R2 bucket $BACKUP_BUCKET"

  # Keep the newest KEEP_DAYS days (today included). Only <date>.dump / <date>.json keys
  # under the prefix are ever deleted, and never today's.
  cutoff=$(date -u -d "$date -$((KEEP_DAYS - 1)) days" +%F)
  keys=$(r2_keys) || fail "could not list the backups in R2"
  while IFS= read -r key; do
    d=${key#"$BACKUP_PREFIX"}
    d=${d%.*}
    [[ "$key" =~ ^${BACKUP_PREFIX}[0-9]{4}-[0-9]{2}-[0-9]{2}\.(dump|json)$ ]] || continue
    [[ "$d" < "$cutoff" && "$d" != "$date" ]] || continue
    r2 s3 rm "s3://$BACKUP_BUCKET/$key" --only-show-errors || fail "could not delete $key"
    removed=$((removed + 1))
  done <<<"$keys"
  note "retention: kept backups from $cutoff on, deleted $removed old object(s)"
}

# ---------------------------------------------------------------- fetch
fetch() {
  need_r2
  local date base
  date=$(complete_dates | tail -n1)
  [[ "$date" =~ $DATE_RE ]] || fail "no complete backup (<date>.dump + <date>.json) in R2"
  base="${BACKUP_PREFIX}${date}"
  rm -f "$DUMP" "$META"
  r2 s3 cp "s3://$BACKUP_BUCKET/$base.dump" "$DUMP" --only-show-errors || fail "download of $base.dump failed"
  r2 s3 cp "s3://$BACKUP_BUCKET/$base.json" "$META" --only-show-errors || fail "download of $base.json failed"
  [[ "$(sha256sum "$DUMP" | cut -d' ' -f1)" == "$(jq -r .sha256 "$META")" ]] \
    || fail "$base.dump does not match the sha256 in $base.json"
  note "fetched the latest backup $base.dump (sha256 verified)"
}

# ---------------------------------------------------------------- restore
# neon_get <path>: JSON from the Neon API; on HTTP error, Neon's message only.
neon_get() {
  local body status
  body=$(mktemp)
  status=$(curl -sS -o "$body" -w '%{http_code}' -H "Authorization: Bearer ${NEON_API_KEY}" \
    -H "Accept: application/json" "${NEON_API}/projects/${NEON_PROJECT_ID}$1") \
    || { rm -f "$body"; fail "GET $1: request failed"; }
  if [[ "$status" != 2* ]]; then
    local msg
    msg=$(jq -r '.message // empty' "$body" 2>/dev/null || true)
    rm -f "$body"
    fail "GET $1: HTTP $status $msg"
  fi
  cat "$body"
  rm -f "$body"
}

restore() {
  local id=$1 url branch prod_host host target counts users nodes want_users want_nodes
  [[ "$id" =~ $BRANCH_RE ]] || fail "not a Neon branch id: '$id'"
  : "${NEON_API_KEY:?NEON_API_KEY is not set}" "${NEON_PROJECT_ID:?NEON_PROJECT_ID is not set}"
  [[ -f "$DUMP" && -f "$META" ]] || fail "no fetched backup to restore (run 'fetch' first)"
  prod_url
  url=$PROD_URL
  prod_host=$(host_of "$url")

  # The target must be a temporary ci/ branch, never the default or a protected branch.
  branch=$(neon_get "/branches/$id")
  jq -e '.branch.name | startswith("ci/")' <<<"$branch" >/dev/null \
    || fail "refusing to restore into branch $id: not a ci/ branch"
  jq -e '(.branch.default // false) == false and (.branch.protected // false) == false' \
    <<<"$branch" >/dev/null || fail "refusing to restore into branch $id: default or protected"
  host=$(neon_get "/branches/$id/endpoints" \
    | jq -r '[.endpoints[] | select(.type == "read_write") | .host] | first // empty')
  [[ "$host" =~ ^[a-z0-9.-]+$ ]] || fail "branch $id has no read-write endpoint"
  [[ "$host" != "$prod_host" && "$host" != *-pooler.* ]] \
    || fail "refusing to restore: the branch endpoint is the production host"

  # A Neon branch copies the roles and passwords of its parent, so the DDL role (owner of the
  # tables) signs in with the same credentials on the branch host.
  target=${url/"@$prod_host"/"@$host"}
  [[ "$(host_of "$target")" == "$host" ]] || fail "could not point the URL at branch $id"
  mask "$target"

  # --clean drops the branch's copy of every object in the dump first, so the rows after the
  # restore come from the dump alone.
  pg_restore --clean --if-exists --single-transaction --exit-on-error --dbname="$target" "$DUMP" \
    >"$TMP/restore.log" 2>&1 || { tail -n 20 "$TMP/restore.log"; fail "pg_restore into branch $id failed"; }
  counts=$(psql -X -A -t -v ON_ERROR_STOP=1 --dbname="$target" \
    -c "SELECT (SELECT count(*) FROM users) || ' ' || (SELECT count(*) FROM nodes)") \
    || fail "could not count rows on branch $id"
  read -r users nodes <<<"$counts"
  want_users=$(jq -r .counts.users "$META")
  want_nodes=$(jq -r .counts.nodes "$META")
  [[ "$users" == "$want_users" && "$nodes" == "$want_nodes" ]] \
    || fail "row counts differ: restored users=$users nodes=$nodes, dump time users=$want_users nodes=$want_nodes"
  note "restore rehearsal passed: $(jq -r .date "$META").dump restored into $id, users=$users nodes=$nodes match the dump"
}

case "${1:-}" in
  dump | upload | fetch) "$1" ;;
  install-client) [[ $# -eq 2 ]] || fail "usage: $0 install-client <major>"; install_client "$2" ;;
  restore) [[ $# -eq 2 ]] || fail "usage: $0 restore <branch_id>"; restore "$2" ;;
  _snapshot-dump) snapshot_dump ;;
  *) echo "usage: $0 install-client <major>|dump|upload|fetch|restore <branch_id>" >&2; exit 2 ;;
esac
