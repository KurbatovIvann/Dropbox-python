# Runbook: a failed production deploy

Production changes only through `.github/workflows/deploy.yml` (ADR-007). It has three jobs:

1. `release gate` (`scripts/deploy/release.py check`, DRO-78): before any migration, lists the PRs
   merged since the last release tag and refuses the release if a critical one lacks a Code Owner
   approval.
2. `deploy` (`.github/scripts/deploy.sh`): build, migrate, staged smoke, promote, signed-in smoke,
   watch, rollback on failure.
3. `tag release` (`scripts/deploy/release.py publish`): only after `deploy` succeeded, tags the
   deployed commit `vX.Y.Z` and publishes a GitHub Release with the PR list.

Every outcome is a notice or error annotation on its job and a line in the job summary.

## Release gate and version tags

The gate reads every PR merged into main since the highest `vX.Y.Z` tag (every merged PR before
the first release). For each one it computes the tier with `scripts/merge_policy` (paths in
`policy/tiers.yml`, PR labels and the Linear issue's risk labels). A critical PR passes if a code
owner approved its merged HEAD, or, until DRO-3, if a code owner merged it.

| Annotation (`release gate`) | Meaning | What to do |
| -- | -- | -- |
| `PR #N is tier critical (…) but has no Code Owner approval …` | A critical change reached main without the human gate. Nothing was migrated or deployed. | A code owner reviews PR #N. If it is sound, approve its HEAD commit (`gh api -X POST repos/KurbatovIvann/Dropbox-python/pulls/N/reviews -f event=APPROVE -f commit_id=<head sha>`) and re-run. If it is not, revert it through a new PR; the gate keeps failing until PR #N is approved, so a human decides there. |
| `commit … on main was not merged through a pull request in this release` | A commit on main belongs to no PR merged in this range (a direct push, or a cherry-pick of an old PR). Rebase merges are fine: every commit of the PR is matched to it. | Find out how it got there (the ruleset should forbid direct pushes) and treat it like an unapproved critical change. |
| `the last release tag is not an ancestor of …` | The newest release is not on main. | A human looks at that release and its tag; re-run after fixing. |
| `LINEAR_API_KEY is not set …` / an HTTP error | A fact could not be read; the gate fails closed. | Fix the secret or wait for the API, then re-run. |

| `tag vX.Y.Z was moved off the commit its Release recorded` | Someone force-pushed a release tag. The gate refuses to guess the baseline. | A human finds out who moved it and puts it back on the Release's `target_commitish`, then re-runs. |
| `release vX.Y.Z has no successful deploy.yml run on main for its commit` | A Release by `github-actions[bot]` exists for a commit this workflow never deployed successfully on main (another workflow made it). | A human checks where that Release came from, deletes it and its tag, then re-runs. |

A release counts only if this workflow published its GitHub Release (`github-actions[bot]`, not a
draft or prerelease), its tag still points at the commit the Release recorded, and a run of
`deploy.yml` on main succeeded on that commit (Actions runs API). Later deploys of other commits do
not affect this. A `vX.Y.Z` tag pushed by hand is ignored, so it cannot skip PRs; never tag by hand
to get past the gate.

**To do for a human (settings):** there is no tag ruleset yet (only `main-protection`). Add one on
`refs/tags/v*` that blocks creating, updating and deleting release tags except by the workflow, so
tampering is prevented and not only detected.

Versions: the first release is `v0.1.0`. After that, a minor bump if any PR title is a `feat` (or
marks a breaking change `type!:`), otherwise a patch bump. A re-run of a commit that is already
tagged deploys again but creates no new tag. A failed or rolled-back release gets no tag; its PRs
are part of the next successful one.

If `tag release` itself fails after a good deploy, production is fine: re-run only that job. It is
idempotent and never moves an existing tag.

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
