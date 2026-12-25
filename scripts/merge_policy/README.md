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
forks). It computes the tier with the same script, then, as the `dropbox-python-agent` bot:
`gh pr merge --auto --squash` for low/medium/high, `--disable-auto` for critical.

## Controller

`merge_policy/controller/` finds the one next step for every open pull request and for the Linear
queue. `.github/workflows/controller.yml` runs it after each CI, `merge-policy` and `agent-pr` run
and shows the answers on the run's page. On every pull request it takes four steps itself, as the agents' bot:
**update the branch, mark ready, turn on auto-merge, add `needs-human`** (with a comment that says
why). On its own pull requests it also **starts agents**, see below. It is meant to replace the
local conveyor step by step, and until then the conveyor keeps working.

It remembers nothing. Each run reads the real state and takes the first rule that applies:

| State of the pull request | Next step |
| -- | -- |
| Paused, `needs-human`, or an agent started less than 60 min ago | wait |
| Its Linear issue is closed | ask to close the pull request |
| Its own pull request has no changes yet | start the author |
| Conflict with `main` | repair |
| Behind `main`, no failed review | update the branch (no agent) |
| A required check is red | repair |
| CI still runs; not started after 30 min | wait; `needs-human` |
| A review failed | repair |
| A review is missing | start the review |
| Green draft | mark ready |
| Green and ready | critical: the owner merges; else auto-merge, turned on if it is off |

A repair is allowed until `fix-round-2`, and an agent that dies is started again once per commit.
After that the step is `needs-human`. The same happens when a pull request waits for somebody (an
agent, the owner, auto-merge) and nothing happens for 6 hours, or when a step of the controller
itself still fails by then, so nothing stops without a sign. The required checks come from the
live ruleset, and the tier and the reviews from the same code as the gate above. A pull request
that merges while the controller is at work is finished, not failed.

- An unset `AGENTS_PAUSED` counts as paused here, because this code acts. So does a Linear that
  cannot be read, and the project label `agents-paused`.
- Forks and Dependabot pull requests are left alone.
- An update is a new commit, so it drops the verdicts on the old one. The ruleset demands an
  up-to-date branch, so they could not have been used for a merge. If a push to your branch is
  rejected, the bot has updated it: fetch, merge and push again.
- To stop it at once: set `AGENTS_PAUSED` to anything but `false`. For one pull request: add
  `needs-human`.
- The code sits in this package because it must agree with the gate, and because a new package
  under `scripts/` stops the local conveyor until its owner trusts it again.

`tests/test_controller_steps.py` replays real moments of PRs #73, #86, #89 and #111, then failures:
a killed session, a conflict, a doubled event, CI that never starts.

### Agents

The controller does whole tasks on its own, one at a time:

1. It takes the most urgent **Todo issue with the label `agent-cloud`** that has no `needs-human`, no
   open blocker and no earlier pull request. The local conveyor takes `agent-ready`, and the
   controller leaves an issue with both labels to it. A merge wakes the controller, so the next issue
   starts within a minute. Adding the label wakes nothing: for the first issue of an idle queue, run
   the `controller` workflow by hand.
2. It opens the empty draft pull request `agent/dro-<n>`. That is the claim, and it is
   final: an issue whose pull request was closed is not taken again. Open a new issue for that.
3. It starts a Claude cloud session for the author, the review and each repair. A session does one
   job by [.claude/cloud-worker.md](../../.claude/cloud-worker.md) and ends. It pushes its own
   `claude/*` branch, and `agent-pr.yml` moves the pull request to that commit.

A start is an API call to one scheduled task of the owner (`AGENT_ROUTINE_ID`), whose stored prompt
says what a session may do. The call carries no text, because a scheduled task of a project runs only
its saved prompt. So the assignment is on GitHub: before the call the controller posts the commit
status `agent-run`, for example "start repair, attempt 1: CI is red: lint", and the session looks for
it. Because the record comes first, a crash or a doubled event cannot start two sessions. The
controller reads that status back only from the bot. A run is over when its result is there: a new
commit, or the last verdict.

- A start refused by the API (the usage limit is used up, the task is paused) is not an attempt. It
  is tried again after 30 minutes, and after 6 hours a human is called.
- After two runs without a result the controller calls a human. The count belongs to the commit, so
  removing `needs-human` alone calls them again at once: push a commit first, or close the pull
  request.
- At most 20 sessions start in 24 hours (`STARTS_PER_DAY`).
- Without the secret `AGENT_FIRE_TOKEN` it takes no issues and starts nothing. Deleting the secret,
  or pausing the scheduled task, stops the agents and keeps the rest working.
- Pull requests of people and other sessions get no agents: "start review" there means that somebody
  should.
- A session reads the text of its issue in Linear. The controller never prints it.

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
