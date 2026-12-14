# Runbook: restore the production database from a backup

Owner: a human (restoring production is outside agent rights, ADR-002). Source: ADR-007, DRO-25.

## What exists

- **Daily backup.** The workflow `backup` (`.github/workflows/backup.yml`) runs every day at
  03:17 UTC in the GitHub Environment `production`. It dumps the production database (Neon
  branch `main`) with `pg_dump --format=custom` and uploads two objects to the R2 bucket
  `dbx-prod`:
  - `backups/YYYY-MM-DD.dump`: the dump of the scheduled run (UTC date). A manual run, or a
    rerun on a day that already has a backup, writes `backups/YYYY-MM-DDTHHMMSSZ.dump` instead.
    An existing backup is never overwritten.
  - `backups/<stamp>.json`: metadata. `counts.users` and `counts.nodes` are the row counts in
    the same snapshot the dump was taken from; `sha256` and `size` describe the dump;
    `server_version` is the Postgres version of production.
  A backup is complete only when both objects exist. Backups older than 14 days are deleted,
  except while the repository variable `AGENTS_PAUSED` is `true`: then nothing is deleted.
- **Restore rehearsal.** The same workflow, run by hand with `restore-rehearsal` checked, makes a
  backup (unless `backup` is unchecked), then restores the newest complete backup into a temporary Neon branch
  `ci/restore-<run>` made from `main`, checks that the row counts of `users` and `nodes` equal the
  counts in the metadata, and deletes the branch (it also expires after 2 hours).
- **Not covered:** file bytes in R2 (`dbx-prod` outside `backups/`) are not in the dump; rows of
  `nodes` point at them by key. Point-in-time restore is Neon history, not this runbook.
- **Not covered: Neon Auth.** The dump holds every schema except `neon_auth`
  (`--exclude-schema=neon_auth`). That schema (accounts, sessions, password hashes) belongs to
  Neon Auth: `dbx_migrator` cannot read it, and its secrets must not be copied into R2.
  - Identity is `users.id` = the Neon Auth `sub`. A restore of the app data matches the
    accounts only while Neon Auth on `main` still has them.
  - Neon Auth data can be recovered only through Neon history, which on the Free plan covers
    about **6 hours** (and at most 1 GB of changes). After that window a lost `neon_auth` is
    gone: returning users would sign up again with a new `sub`, and their restored files stay
    under the old `sub`, unreachable. This gap is an accepted risk for now (DRO-66).
  - **Never re-link** restored `users` rows to Neon Auth accounts by email (or anything other
    than the original `sub`): that could hand one person's files to another. Re-linking is a
    separate, reviewed decision, not a runbook step.

Secrets used (environment `production`): `DATABASE_URL_MIGRATIONS` (direct URL of the DDL role
`dbx_migrator`, which owns the tables), `BACKUP_R2_ACCESS_KEY_ID` and
`BACKUP_R2_SECRET_ACCESS_KEY` (R2 token for the bucket `dbx-prod`), `NEON_API_KEY` (rehearsal only).
Variable: `NEON_PROJECT_ID`.

## 1. Rehearse (no effect on production)

Do this once after any change to the backup, and before a real restore if the last rehearsal
is older than a month.

**After damage, do not take a new backup until the restore is done:** a backup of the damaged
database is newer than the good ones, so the rehearsal and `fetch` would pick it. Uncheck
`backup` for any run of the workflow until then. The scheduled run still makes its daily backup,
under its own key; it never replaces an older one, and while `AGENTS_PAUSED` is `true` it deletes
nothing. When you pick a backup by hand (section 2, step 3), take the newest one from **before**
the damage, not the newest one.

1. GitHub → Actions → `backup` → **Run workflow** on `main`, check `restore-rehearsal`. Before a
   real restore, also uncheck `backup`.
2. Wait for both jobs. The job summary of `restore-rehearsal` ends with
   `restore rehearsal passed: <date>.dump restored into br-…, users=N nodes=M match the dump`.
3. If it fails, the annotation says which step: no complete backup, sha256 mismatch,
   `pg_restore` error, or `row counts differ`. For a `pg_restore` error the step log shows only
   the number of error lines and up to six `pg_restore: error:` / `pg_restore: from TOC entry`
   lines (the TOC line names the object) cut before the server message: server messages (`ERROR`, `DETAIL`, `CONTEXT`) can quote row data and the log is
   public. To see the full error, repeat section 2 steps 3 to 5 on your machine.

## 2. Restore production

Use this only when production data is lost or corrupted and Neon history cannot bring it back.
It replaces every table in the dump with its content at dump time: all writes made after
the dump are lost.

Prerequisites on your machine: `aws` CLI v2, `jq`, and the Postgres client of the production
major version (see `server_version` in the metadata, e.g. `postgresql-client-18`). Credentials:
an R2 token with read access to `dbx-prod`, and the direct URL of `dbx_migrator` (Neon console →
branch `main` → Connect, pooling **off**). Keep both in your shell only; never paste them into
an issue, PR or log.

1. **Stop writes.** Set the repository variable `AGENTS_PAUSED` to `true` and the project label
   `agents-paused`. Then lock the app role out of the database; this takes effect at once, unlike
   a Vercel environment change, which only applies to new deployments. In the Neon console →
   SQL Editor, branch `main`, database `neondb`, as the project owner role (the role Neon
   created with the project, `neondb_owner` by default):

   ```sql
   ALTER ROLE dbx_app NOLOGIN;
   SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE usename = 'dbx_app';
   SELECT count(*) FROM pg_stat_activity WHERE usename = 'dbx_app';  -- must be 0
   ```

   If `pg_terminate_backend` is refused, restart the compute of `main` (Neon console → Branches
   → `main` → Computes → Restart); `NOLOGIN` keeps the app out afterwards. The API now answers
   with errors instead of writing. `dbx_migrator`, used below, still signs in.
2. **Keep the broken state.** In the Neon console create a branch `incident/<date>` from `main`
   (now). It is the way back if the restore goes wrong.
3. **Pick a backup.**

   ```bash
   export AWS_ACCESS_KEY_ID=… AWS_SECRET_ACCESS_KEY=… AWS_DEFAULT_REGION=auto
   export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
   R2=https://49276fd4d6b30c86d5f5d066739fb2e0.r2.cloudflarestorage.com
   aws --endpoint-url "$R2" s3 ls s3://dbx-prod/backups/
   DATE=YYYY-MM-DD   # or YYYY-MM-DDTHHMMSSZ: newest stamp with .dump and .json from before the damage
   ```

4. **Download and verify.**

   ```bash
   aws --endpoint-url "$R2" s3 cp "s3://dbx-prod/backups/$DATE.dump" backup.dump
   aws --endpoint-url "$R2" s3 cp "s3://dbx-prod/backups/$DATE.json" backup.json
   test "$(sha256sum backup.dump | cut -d' ' -f1)" = "$(jq -r .sha256 backup.json)" && echo sha256 ok
   jq '{server_version, counts}' backup.json
   ```

5. **Restore into a scratch branch first.** In the Neon console create a branch
   `restore/<date>` from `main`; copy its direct host. Branches keep the roles and passwords of
   `main`, so use the `dbx_migrator` URL with the host replaced:

   ```bash
   SCRATCH='postgresql://dbx_migrator:…@<restore branch host>/neondb?sslmode=require'
   pg_restore --clean --if-exists --no-acl --single-transaction --exit-on-error --dbname="$SCRATCH" backup.dump
   psql -XAt "$SCRATCH" -c "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM nodes)"
   ```

   The two numbers must equal `counts.users` and `counts.nodes` in `backup.json`. Check a few
   rows you know. If anything is off, stop and ask; production is still untouched.
6. **Restore production.** Same command against the production direct URL of `dbx_migrator`:

   ```bash
   PROD='postgresql://dbx_migrator:…@<production direct host>/neondb?sslmode=require'
   pg_restore --clean --if-exists --no-acl --single-transaction --exit-on-error --dbname="$PROD" backup.dump
   psql -XAt "$PROD" -c "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM nodes)"
   ```

   `--single-transaction` makes it all or nothing: on any error production keeps its previous
   state. The counts must again equal the metadata.

   `--no-acl` is needed because the dump also carries default privileges of Neon's own roles
   (`neondb_owner`, `cloud_admin`), which `dbx_migrator` may not set. It also skips the app's
   grants, so give them back (the same grants as migration 0003), as `dbx_migrator`:

   ```bash
   psql -X -v ON_ERROR_STOP=1 "$PROD" <<'SQL'
   GRANT USAGE ON SCHEMA public TO dbx_app;
   GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dbx_app;
   GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dbx_app;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO dbx_app;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO dbx_app;
   SQL
   psql -XAt "$PROD" -c "SELECT has_table_privilege('dbx_app', 'nodes', 'INSERT') AND has_table_privilege('dbx_app', 'users', 'UPDATE')"
   ```

   The last line must print `t`.
7. **Bring the schema forward.** The dump carries `alembic_version` from dump time. Do not use
   the `deploy` workflow here: it skips its job while `AGENTS_PAUSED` is `true`. Run the same
   migration the deploy runs, from a checkout of `main` (`make install` done):

   ```bash
   git switch main && git pull
   DBX_MIGRATIONS_DATABASE_URL="$PROD" DBX_ENVIRONMENT=production make be-migrate
   psql -XAt "$PROD" -c "SELECT version_num FROM alembic_version"
   uv run alembic heads
   ```

   The two revisions must be equal (migrations are additive, ADR-007). If not, stop and ask.
8. **Reopen.** Let the app role back in (Neon SQL Editor, as in step 1):
   `ALTER ROLE dbx_app LOGIN;`. Check `https://dropbox-python.vercel.app/api/v1/readyz`, then set
   `AGENTS_PAUSED` back to `false` and remove `agents-paused`.
9. **Clean up.** Delete `backup.dump`, `backup.json` and the shell variables (`unset PROD SCRATCH`). Delete the Neon
   branch `restore/<date>`; keep `incident/<date>` until the incident review is done (Neon Free
   allows 10 branches). Write the incident with the Linear incident template; list uploads made
   after the dump (their R2 objects exist but their rows are gone).
