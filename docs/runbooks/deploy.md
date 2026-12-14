# Runbook: a failed production deploy

Production changes only through `.github/workflows/deploy.yml` (ADR-007). Its logic is in
`.github/scripts/deploy.sh`; every outcome is a notice or error annotation on the `deploy` job and a
line in the job summary.

## Read the failure

| Annotation | Meaning | What to do |
| -- | -- | -- |
| `smoke: /api/v1/readyz is not ready on staged dpl_… (postgres=ok, storage=HTTP 403)` | A dependency probe failed on the staged deployment. Production is unchanged. The brackets list each check with `ok` or its reason. | Fix the dependency (below), then re-run the workflow. |
| `… (no checks in the response)` | `/readyz` did not answer with the app's JSON, e.g. Vercel Authentication or a crash. | Check the bypass secret and the Vercel runtime logs of that deployment. |
| `smoke: the anonymous browser test failed on staged …` | The SPA did not load on staged. Production is unchanged. | See the Playwright annotations of the step. |
| `smoke: sign-in and upload failed on https://dropbox-python.vercel.app after promote; rolling back` | The signed-in smoke failed on the domain. | Look for `rolled back: production serves dpl_… again`. |

Common readiness reasons:

- `storage=HTTP 403`: the R2 keys in Vercel no longer match the token. Rolling the `dbx-prod-app`
  token in Cloudflare invalidates its secret at once, so update the Vercel **Production**
  `R2_SECRET_ACCESS_KEY` in the same sitting. Vercel reads env vars at deploy time: re-run the deploy
  afterwards. The backup job uses its own `BACKUP_R2_*` secrets.
- `postgres=timeout` or an error type: check Neon (compute, role `dbx_app` LOGIN, the integration's
  `DATABASE_URL`).

## No rollback target

The release rolls back by promoting the last known good deployment: the newest successful GitHub
Deployment of this workflow, or else the deployment that served before. If neither passes
validation (for example the first release), the summary says "a failed release will not be rolled
back". **Then a failure after promote leaves the new, failing deployment serving.** A human promotes a known
good deployment by hand from the Vercel dashboard (Deployments → … → Promote) or with
`vercel promote <dpl_id>`; agents report it and do not promote by hand.

## Re-run

Dispatch the workflow on `main` (`Actions → deploy → Run workflow`, or
`gh api -X POST repos/KurbatovIvann/Dropbox-python/actions/workflows/deploy.yml/dispatches -f ref=main`).
