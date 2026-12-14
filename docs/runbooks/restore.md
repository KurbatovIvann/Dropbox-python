# Runbook: restore the production database from a backup

Owner: a human (restoring production is outside agent rights, ADR-002). Source: ADR-007, DRO-25.

## What exists

- **Daily backup.** The workflow `backup` (`.github/workflows/backup.yml`) runs every day at
  03:17 UTC in the GitHub Environment `production`. It dumps the production database (Neon
  branch `main`) with `pg_dump --format=custom` and uploads two objects to the R2 bucket
  `dbx-prod`:
  - `backups/YYYY-MM-DD.dump`: the dump (UTC date of the run; a second run that day replaces it).
  - `backups/YYYY-MM-DD.json`: metadata. `counts.users` and `counts.nodes` are the row counts in
    the same snapshot the dump was taken from; `sha256` and `size` describe the dump;
    `server_version` is the Postgres version of production.
  A backup is complete only when both objects exist. Backups older than 14 days are deleted.
- **Restore rehearsal.** The same workflow, run by hand with `restore-rehearsal` checked, makes a
  backup, then restores the newest complete backup into a temporary Neon branch
  `ci/restore-<run>` made from `main`, checks that the row counts of `users` and `nodes` equal the
  counts in the metadata, and deletes the branch (it also expires after 2 hours).
- **Not covered:** file bytes in R2 (`dbx-prod` outside `backups/`) are not in the dump; rows of
  `nodes` point at them by key. Point-in-time restore is Neon history, not this runbook.

Secrets used (environment `production`): `DATABASE_URL_MIGRATIONS` (direct URL of the DDL role
`dbx_migrator`, which owns the tables), `BACKUP_R2_ACCESS_KEY_ID` and
`BACKUP_R2_SECRET_ACCESS_KEY` (R2 token for the bucket `dbx-prod`), `NEON_API_KEY` (rehearsal only).
Variable: `NEON_PROJECT_ID`.

## 1. Rehearse (no effect on production)

Do this once after any change to the backup, and before a real restore if the last rehearsal
is older than a month.

1. GitHub → Actions → `backup` → **Run workflow** on `main`, check `restore-rehearsal`.
2. Wait for both jobs. The job summary of `restore-rehearsal` ends with
   `restore rehearsal passed: <date>.dump restored into br-…, users=N nodes=M match the dump`.
3. If it fails, the annotation says which step: no complete backup, sha256 mismatch,
   `pg_restore` error (the last 20 lines of its log are in the step log), or `row counts differ`.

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
   `agents-paused`, then put the app in maintenance (promote nothing new; if needed, remove
   `DATABASE_URL` from the Vercel production environment so the API stops writing).
2. **Keep the broken state.** In the Neon console create a branch `incident/<date>` from `main`
   (now). It is the way back if the restore goes wrong.
3. **Pick a backup.**

   ```bash
   export AWS_ACCESS_KEY_ID=… AWS_SECRET_ACCESS_KEY=… AWS_DEFAULT_REGION=auto
   export AWS_REQUEST_CHECKSUM_CALCULATION=when_required AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
   R2=https://49276fd4d6b30c86d5f5d066739fb2e0.r2.cloudflarestorage.com
   aws --endpoint-url "$R2" s3 ls s3://dbx-prod/backups/
   DATE=YYYY-MM-DD   # the newest date that has both .dump and .json, before the damage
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
   pg_restore --clean --if-exists --single-transaction --exit-on-error --dbname="$SCRATCH" backup.dump
   psql -XAt "$SCRATCH" -c "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM nodes)"
   ```

   The two numbers must equal `counts.users` and `counts.nodes` in `backup.json`. Check a few
   rows you know. If anything is off, stop and ask; production is still untouched.
6. **Restore production.** Same command against the production direct URL of `dbx_migrator`:

   ```bash
   PROD='postgresql://dbx_migrator:…@<production direct host>/neondb?sslmode=require'
   pg_restore --clean --if-exists --single-transaction --exit-on-error --dbname="$PROD" backup.dump
   psql -XAt "$PROD" -c "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM nodes)"
   ```

   `--single-transaction` makes it all or nothing: on any error production keeps its previous
   state. The counts must again equal the metadata.
7. **Bring the schema forward.** The dump carries `alembic_version` from dump time. Run the
   `deploy` workflow on `main` (Actions → deploy → Run workflow): its migrate step applies any
   newer migrations (they are additive, ADR-007).
8. **Reopen.** Restore `DATABASE_URL` in Vercel if you removed it, check
   `https://dropbox-python.vercel.app/api/v1/readyz`, then set `AGENTS_PAUSED` back to `false`
   and remove `agents-paused`.
9. **Clean up.** Delete `backup.dump`, `backup.json` and the shell variables. Delete the Neon
   branch `restore/<date>`; keep `incident/<date>` until the incident review is done (Neon Free
   allows 10 branches). Write the incident with the Linear incident template; list uploads made
   after the dump (their R2 objects exist but their rows are gone).
