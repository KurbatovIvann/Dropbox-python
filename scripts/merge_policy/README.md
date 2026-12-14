# merge-policy

The deterministic merge gate from ADR-003 (DRO-14). A script, not a model, decides a PR's risk
tier, so no PR text can argue it down.

## What it does

`.github/workflows/merge-policy.yml` posts the commit status **`merge-policy`** on the PR's HEAD:

1. **Path tier.** Every changed file gets the highest tier among the matching rules in
   [`policy/tiers.yml`](../../policy/tiers.yml) (`default` if none match). Renames count the old
   path too; deleting a test file counts as `high` (weakened tests). The PR's path tier is the
   highest file tier.
2. **Risk label.** The tier is raised, never lowered, by risk labels (see below).
3. **Review statuses.** The statuses that `required_statuses` lists for the tier must be
   `success` on HEAD. Missing or pending → `pending`. Any review status in `failure`/`error` →
   `failure` ("a fix round is needed"); with `fix-round-2` → `failure` asking for `needs-human`.
4. **Critical.** Never auto-merges: `merge-policy` fails while auto-merge is on. It also needs an
   approval from a CODEOWNERS user on HEAD. Until DRO-3, PRs are opened under the code owner's own
   account, and GitHub does not let an author approve their own PR; for those PRs the human gate
   is the code owner pressing Merge.
5. **Kill switch.** With the repository variable `AGENTS_PAUSED=true` every PR stays `pending`.

If a fact cannot be read (GitHub or Linear API error, missing `LINEAR_API_KEY`), the status is
`failure`: the gate fails closed.

CI checks (`lint`, `typecheck`, `test-backend`, `test-frontend`, `security`) are not re-checked
here: the `main-protection` ruleset requires them next to `merge-policy`.

## Status contract with the review agents

| Status | Posted by | `success` means |
| -- | -- | -- |
| `ai-review` | Reviewer | APPROVE with no Important findings |
| `qa` | QA | Acceptance tests from the spec pass (ADR-010) |
| `security-review` | Security | No open findings |
| `merge-policy` | this workflow only | The tier's conditions hold |

Required per tier: low `ai-review`; medium `+ qa`; high and critical `+ security-review`;
critical also a Code Owner approval and a manual merge.

Agents in Claude Code cloud sessions cannot call `POST /statuses` (proxy 403). They post the
three review statuses through `.github/workflows/agent-status.yml` (DRO-34): a
`repository_dispatch` with `event_type=agent-status` and `client_payload` `{sha, context,
state, description}`. The bot posts the status, which re-runs this check at once. The relay
accepts only `ai-review`, `qa` and `security-review`, and only on the head of an open PR into
main from this repository, and only when the repository owner's identity dispatches it. The
`dropbox-python-agent` App installation needs the Commit statuses: write permission.

`merge-policy` must be a **required** status check in the `main-protection` ruleset. Without
it, `--auto` merges as soon as CI is green and the reviews are skipped (PR #20, 2026-12-13).

## Who may post the statuses (DRO-90)

Any workflow run can post any commit status with its own `GITHUB_TOKEN`, including one pushed
on a feature branch. So:

- `merge-policy` and the three review statuses are posted only as `dropbox-python-agent[bot]`.
  The ruleset requires `merge-policy` from that app (integration id 6194357), not from GitHub
  Actions in general, and `trusted_status_creators` in `policy/tiers.yml` counts only the bot's
  review statuses.
- The bot's private key, `AGENT_APP_PRIVATE_KEY`, is a secret of the **`agent-bot`
  environment**, whose deployment branch policy allows only `main`. A job on any other ref that
  names the environment is refused, and one that does not name it gets no key. So only main's
  copies of `merge-policy.yml`, `auto-merge.yml`, `agent-pr.yml` and `agent-status.yml` can mint
  the bot's token, and changing those files needs Code Owner review (`.github/` is critical).
- PR and push events reach these workflows through `bot-relay-trigger.yml` and `workflow_run`,
  which always runs the default branch's file; `status`, `schedule` and `repository_dispatch` do
  too. They re-read the PR from the API instead of trusting the triggering run.
- The conveyor refuses to push any branch that touches `.github/`.

CI checks (`lint`, `typecheck`, `test-backend`, `test-frontend`, `security`) stay bound to GitHub
Actions: they must run the PR's code. A forged CI check alone cannot merge anything, because
`merge-policy` still needs the bot's review statuses.

## Where the risk label comes from

From **both** the Linear issue and the PR, and the highest wins:

- **Linear** is the source of truth (ADR-001): the Spec writer and Triage set `risk` there. The
  issue is the `DRO-<n>` in the PR title (else in the branch name). Labels in the `risk` group
  count as tiers, and `fix-round-1/2` are read from there too. Needs the repository secret
  `LINEAR_API_KEY` (a read-only Linear API key). A PR that names an issue fails closed without it.
- **PR labels** `risk:<tier>` (or a bare `low`/`medium`/`high`/`critical`) let anyone raise the
  tier of a PR that has no Linear issue, such as a Dependabot PR.

Labels can only raise the tier above the path tier, so removing a label can never take a PR
below what its paths demand. Any agent can still edit labels (all roles have all Linear tools
until DRO-3), which is why the paths, not the labels, carry the critical guarantees.

## Auto-merge

`.github/workflows/auto-merge.yml` runs on every PR event for branches of this repository (not
forks), through `bot-relay-trigger.yml`. It computes the tier with the same script, then, as the `dropbox-python-agent` bot:
`gh pr merge --auto --squash` for low/medium/high, `--disable-auto` for critical.

## Reused by the release gate

`scripts/deploy/release.py` (DRO-78) computes the tier of every PR in a production release with
`compute_tier` from here, so "critical" has one definition for the merge and the deploy. See
[docs/runbooks/deploy.md](../../docs/runbooks/deploy.md).

## Running it locally

```sh
GITHUB_REPOSITORY=KurbatovIvann/Dropbox-python GITHUB_TOKEN=$(gh auth token) \
LINEAR_API_KEY=... PYTHONPATH=scripts uv run python -m merge_policy evaluate --pr 12
```

Without `--post` it only prints the decision. Tests: `make be-test`.
