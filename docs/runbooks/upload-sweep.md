# Runbook: the production upload sweep

Owner: a human for the first run and for secrets (outside agent rights, ADR-002). Source: DRO-38
(the job), DRO-41 (the schedule).

## What exists

- **Hourly sweep.** The workflow `sweep-uploads` (`.github/workflows/sweep-uploads.yml`) runs at
  minute 17 of every hour, and on demand (Run workflow), in the GitHub Environment `production`.
  It runs `python -m dbx.jobs.sweep_uploads` once through `scripts/deploy/sweep.sh`.
- **Cancelled uploads** (DRO-118), and those that `complete` answered with "Upload expired", are
  released by the first run after their URL expires (15 minutes), not a day later. A PUT that
  began in time can still end after that, so every run checks the keys of released uploads
  again and deletes what landed there. After the 24 hours the node loses its `storage_key`
  and is left alone.
- **Files deleted forever** (DRO-120) are watched the same way for the same 24 hours: until the
  upload URL expires, the same PUT could put the object back uncounted. This also removes the
  object of a file whose own DELETE failed. At most 500 per run, every owner in turn.
- **What a run does.** Uploads whose presigned URL expired more than 24 hours ago and that still
  hold a reservation are either counted (the object landed with the reserved size: the node
  becomes `ready`) or their object is deleted, confirmed gone with a HEAD, and the reservation
  released. At most 500 per run (`DBX_SWEEP_MIN_AGE_HOURS`, `DBX_SWEEP_BATCH_SIZE`: the workflow
  sets neither; a minimum age below 24 is a configuration error, exit 2).
- **Old trash** (DRO-109). After the uploads, the same run deletes what has been in trash for more
  than 30 days, and finishes any "delete forever" that was interrupted: each object is deleted,
  confirmed gone with a HEAD, and only then its bytes are given back. Age and state are checked
  again under a lock, so an item restored meanwhile is left alone. About 500 files per run.
- **Between the runs** (DRO-122). GitHub often starts the hourly run 4 to 10 hours late. So after
  answering `GET /api/v1/me` the API does a small part of the same work itself
  (`dbx/services/cleanup.py`): at most once in 10 minutes, about 25 items of each kind (trash goes
  by up to 100 files of an item), at most 5 seconds per step. It may stop at any point; the next
  run goes on. It logs a warning with a count or an exception type only. In `rate_counters`,
  `cleanup` is a run that started and `cleanup-done` one that reached its end.
- **Outcome.** The run summary and a notice show the counts
  (`scanned counted released skipped failed` for uploads; `expired`, the trashed items due,
  and `purged` and `unpurged`, their files, for trash). Exit 1 (some uploads or trashed files
  failed: they are retried next run, or the job crashed: the annotation names the exception
  type) and exit 2 (config error: it names the setting) fail the run. Exception messages are never printed: the logs of
  this public repository are public, and a database error carries user ids and object keys.
- **Paused** while the repository variable `AGENTS_PAUSED` is `true`: the sweep deletes objects
  and changes quota counters, so an incident is investigated on unchanged data. Reservations of
  abandoned uploads simply wait for the next run. This does not stop the API's own cleanup: for
  that, set `DBX_CLEANUP_ON_REQUEST=false` in the Vercel project's production environment and
  deploy again. Do both when an incident needs unchanged data.

Secrets used (environment `production`):

- `DBX_DATABASE_URL`: the pooled Neon URL of the DML role `dbx_app` (the URL Vercel has as
  `DATABASE_URL`). The script refuses `dbx_migrator` and `neondb_owner`.
- `BACKUP_R2_ACCESS_KEY_ID` and `BACKUP_R2_SECRET_ACCESS_KEY`: the R2 token for the bucket
  `dbx-prod` that backups use. The sweep needs HEAD and DELETE on that bucket.

## Before the first run

1. Add the secret `DBX_DATABASE_URL` to the GitHub Environment `production` (the value of the
   Vercel production `DATABASE_URL`). Until then every run fails with
   "DBX_DATABASE_URL is not set".
2. Migration 0002 (`nodes.released_at`) is applied in production: the deploy workflow applies
   migrations on every push to `main`, so check the last `deploy` run that followed DRO-38 is
   green. Without the column the sweep crashes with `ProgrammingError`.
3. No reservation can be released twice. Before 0002 a soft-deleted pending node was either an
   "Upload expired" node (reservation kept) or a size-mismatch node (reservation already
   released), and nothing on the row tells them apart. Check, as `dbx_app` or `dbx_migrator`:

   ```sql
   SELECT count(*) FROM nodes WHERE status = 'pending' AND deleted_at IS NOT NULL;

   -- Must return no rows: each user's reservation equals the pending uploads still holding one.
   SELECT u.id, u.reserved_bytes, coalesce(sum(n.size), 0) AS pending_bytes
   FROM users u
   LEFT JOIN nodes n
     ON n.owner_id = u.id AND n.status = 'pending' AND n.released_at IS NULL
   GROUP BY u.id, u.reserved_bytes
   HAVING u.reserved_bytes <> coalesce(sum(n.size), 0);
   ```

   The first count must match the expected "Upload expired" nodes. If the second query returns
   rows, do not run the sweep: the difference is a reservation already released. Set
   `released_at = now()` on those mismatch nodes first (a reviewed one-off, not an agent step).
4. Run the workflow once by hand and read the summary: `failed=0`.

## When a run fails

- "DBX_DATABASE_URL ..." or "the R2 key is not set": a secret is missing or wrong in the
  `production` environment (a human fixes it).
- `failed=N` or `unpurged=N`: those uploads or trashed files are retried next hour; if the
  same count fails for several runs, open an issue with the run link.
- "crashed with <exception type>": open an issue with the run link; the traceback frames are in
  the step log.
