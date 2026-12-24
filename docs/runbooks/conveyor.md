# Runbook: the conveyor

Owner: Ivan (the conveyor runs on his WSL with his `gh` sign-in; sessions use the `claude`
sign-in of the user `dbx-agent`). Source: DRO-74 (one pass), DRO-87 (session user), DRO-75 (the
review stage), DRO-77 (Steward), DRO-76 (timer, caps by Kyiv day, cleanup, this runbook).

## Quick start (once, on WSL)

From the checkout (`/home/kurba/projects/dropbox-python`, on an up-to-date `main`):

```sh
make conveyor-setup
```

That is the whole manual part. It asks for your sudo password once, then:

1. creates the session user `dbx-agent` (`make conveyor-session-user`, details in "Setup on WSL");
2. if `dbx-agent`'s Linear MCP is not connected yet, opens `claude` as `dbx-agent`: type
   `/login` (browser sign-in), then `/mcp` → `linear` → Authenticate, then `/exit`;
3. stops timers from an earlier install, then checks that the checkout is a clean `main`
   on `origin/main`, git ≥ 2.29, `gh auth status`, the Linear MCP, and reads the repository
   variable `AGENTS_PAUSED` (any read error other than a 404 stops the install);
4. runs `make conveyor-smoke` (one real sandboxed session as `dbx-agent`, pushes nothing);
5. only if all of that passed: creates `AGENTS_PAUSED=false` if GitHub answered 404 (a
   `true` is left alone), then installs and starts the systemd user timers.

If step 1 printed "WSL settings changed", run `wsl --shutdown` in Windows PowerShell, reopen
WSL and run `make conveyor-setup` again (every step is safe to repeat).

Day to day you need only: **pause** (Linear label `agents-paused`, or `AGENTS_PAUSED=true`),
**logs** (`journalctl --user -u dbx-conveyor -f`), and **stop the timers**
(`make conveyor-uninstall`).

The conveyor holds **no secret**. Every Linear read and write happens inside a `claude` session
through the Linear MCP server of `dbx-agent`'s signed-in CLI; the program itself only handles the lock,
the session cap, `AGENTS_PAUSED`, worktrees, the push, timeouts and the run log.

**Session user (DRO-87).** Every `claude` session runs as the dedicated Linux user `dbx-agent`,
never as Ivan. That user has its own `claude` login, no `gh` or SSH credential, and cannot enter
Ivan's home or write the checkout or the conveyor state. Sessions work in its own clone
(`~dbx-agent/conveyor/repo`, worktrees next to it). The program stays Ivan's: it starts sessions
with `sudo -n -u dbx-agent -- env -i ...` (a sudoers rule lets only Ivan do that, without a
password), takes the session's branch as a `git bundle` on stdout, fetches it into a private ref
with object checks, checks it and pushes it with his credentials. Ivan's git never runs inside
`dbx-agent`'s repository, whose config that user controls. Before any session, a probe run as
`dbx-agent` must find nothing it can reach (see "Session user" below); otherwise the pass stops
and logs `unsafe`.

**Trust split.** Sessions run without GitHub credentials: no `GH_TOKEN`/`GITHUB_TOKEN`, no SSH
agent, an empty `GH_CONFIG_DIR`, no global git config (`GIT_CONFIG_GLOBAL=/dev/null`; the
author comes from `GIT_AUTHOR_*`/`GIT_COMMITTER_*`), and no credential helper.
They get no `gh` tool. Only the program, outside any session, uses Ivan's `gh` and git
credentials: to read `AGENTS_PAUSED`, push the claimed branch and look up its PR. Every session
also gets `--settings` (command-line settings outrank user and project files) that:

- disable bypass and auto mode;
- disable all hooks (`disableAllHooks`): command hooks run outside the sandbox, and the
  repository's own hooks run `make`, whose Makefile the session can edit. The Implementer runs
  `make format` and `make check` itself, inside the sandbox;
- keep the file tools inside the working directory and deny `Read` of `~/.config/gh`, `~/.ssh`,
  `~/.git-credentials`, `~/.claude`, `~/.claude.json`, `~/.aws`, the conveyor state and the checkout's
  `scripts/` and `Makefile`;
- run Bash in the Claude Code sandbox with `failIfUnavailable` and no unsandboxed fallback:
  the same paths are unreadable; the read block hides the rest of the home dir except the
  toolchain (`~/.local/share/uv/python` and, for `uv`, `node`, `pnpm` and `corepack` found
  on `PATH`, the directory that holds the binary plus a sibling `lib`, never a shared parent
  such as `~/.local` or `~/.cargo`, and never one inside or above a credential path or a
  conveyor directory, re-opened with `allowRead`); writes are allowed only in
  the worktree, the parts of the shared `.git` a commit needs (`objects`, `refs`, `logs`,
  `worktrees`; never `.git` itself, so no `config`, `hooks` or `commondir`; deleting refs
  fails in sessions because `packed-refs.lock` lives at the top level)
  and the sessions' own package
  caches under `~dbx-agent/conveyor/session/` (`UV_CACHE_DIR`, the pnpm store, `COREPACK_HOME`,
  `XDG_CACHE_HOME`, with copy instead of hardlinks); the network reaches only `pypi.org`,
  `files.pythonhosted.org` and `registry.npmjs.org`.

Since DRO-87 sessions cannot write the checkout's `.git` at all; the checks below stay as a
second line. Host git pins `GIT_DIR`/`GIT_COMMON_DIR` to the checkout's `.git`, fetches and pushes the
fixed URL `https://github.com/KurbatovIvann/Dropbox-python.git` (so `origin` may be SSH),
allows only the `https` transport (`protocol.allow=never`), sets
`core.alternateRefsCommand=true`, and runs without hooks or fsmonitor. Before any host git
command that writes refs, it refuses if `.git/refs`, `logs`, `worktrees` or `objects` holds a
symlink, a directory that is not `rwx` for the owner (it could hide one from the scan), an
unreadable path, or `objects/info/alternates` (git never creates them; host git would follow a
planted symlink and write outside the sandbox). The trust latch also records those symlinks
and requires `.git/commondir` and `alternates` to stay absent, and it covers every top-level
file in `scripts/`, which `PYTHONPATH=scripts` puts ahead of the standard library
(`python -P` keeps the checkout root off `sys.path`).

Sessions never write a directory the host loads code from. The host's own caches
(`~/.cache/uv`, the pnpm store, corepack) hardlink into the checkout's `.venv` and
`node_modules`, which run outside the sandbox, so they stay read-only to sessions. The
conveyor itself is stdlib only and runs outside the project venv
(`uv run --no-project --isolated python -s`), so no `.pth` file in a venv reaches it.

Git inside a session cannot reach GitHub either: SSH is `/bin/false`, there is no credential
helper or askpass, and `pushInsteadOf` sends pushes to GitHub to `/dev/null`.

## What one pass does

`make conveyor` runs `python -m conveyor` once (`scripts/conveyor/`):

1. **Kill switch.** Reads the repository variable `AGENTS_PAUSED` with the local `gh`
   (`gh api repos/KurbatovIvann/Dropbox-python/actions/variables/AGENTS_PAUSED`). Unless it reads
   `false`, the pass prints why and exits without any write. **The variable must exist and be
   `false`**: missing or unreadable counts as paused. The Linear label `agents-paused` is checked
   by each session before any Linear write.
2. **Trust latch.** First the program walks `.git/{objects,refs,logs,worktrees}` without
   following links: any symlink, FIFO, socket or other non-regular file, any directory it
   cannot list or that is not `rwx` for its
   owner, and an `objects/info/alternates` file stop the pass (log `untrusted`)
   before git runs, and `make conveyor-trust` refuses to record them. Then it hashes the files
   that steer its own git commands or its code: the checkout's `.git/config`, `~/.gitconfig`,
   the XDG git config, every file they `include`, `.git/hooks/*`, worktree `config.worktree`
   files, a `commondir` file, `scripts/conveyor/**`, the top-level files in `scripts/`, each `scripts/*/__init__.py`
   and the list of names in `scripts/` (all of it is on `PYTHONPATH`), and the `Makefile`. It
   reads them as files and runs no git before the check. The first pass records
   the hash in `<state_dir>/trusted.fingerprint`; a later pass with a different hash exits
   without any write, naming the changed files, until Ivan reviews the change and runs
   `make conveyor-trust`. Worktrees are created with `--no-track`, so a claim itself never
   changes `.git/config`.
3. **Budgets.** Work sessions (claim, implement, report) have a daily cap, and a pass needs
   room for all three. A day is a calendar day in Europe/Kyiv (`CONVEYOR_TIMEZONE`): when a cap
   is reached the pass prints `daily ... cap reached (n/cap); nothing claimed until midnight
   Europe/Kyiv` to the journal and starts nothing. Pick sessions have their own cap, and after a pick that found nothing
   or a claim that answered `SKIPPED`, the next passes back off for `idle_backoff_s`, so idle
   polls cannot use up the day.
4. **Resume.** If an earlier pass stopped on the kill switch after the Implementer finished
   (`push_pending`), this pass first runs a read-only check session (does the claim still
   stand: In Progress, claim comment, no `needs-human`), re-reads `AGENTS_PAUSED`, and then
   goes to the push (step 9). If the claim is gone it pushes nothing; if either kill switch is
   on (label or variable) the push stays pending, and a label pause backs off like an idle pick. If it stopped after the
   claim, it continues at the worktree (step 7). A claim is never left without its work.
   Resumed work obeys the work cap and the idle back-off.
4b. **Review** (DRO-75, see "The review stage" below). Open agent PRs come before new work:
   if a PR's HEAD lacks a verdict, the pass runs the missing roles on that one PR and ends.
   Marking finished PRs ready costs no session and does not end the pass.
5. **Pick** (read-only session, `claude -p --agent implementer`, Linear read tools only). It
   names the next eligible issue per Agent conventions §3 (Todo, `agent-ready`, no
   `needs-human`, no assignee or claim comment, blockers Done, fewer than two In Progress).
   Its final line is `NONE` or `{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}`; the program
   validates both strictly. A bad answer stops the pass; nothing was written.
6. **Claim.** The program re-checks `AGENTS_PAUSED`, then a session with only Linear `save_issue`/`save_comment` (or their renamed equivalents `UpdateIssue`/`CreateIssue`/`PostComment`) re-checks eligibility and
   the `agents-paused` label, moves exactly that issue to In Progress, assigns itself and posts
   `**Claim · Implementer** · branch dro-<n>-<slug>`; answers `CLAIMED` or `SKIPPED`. Any other
   ending goes to a human (step 10), because the program already knows the issue.
7. **Worktree.** Re-checks `AGENTS_PAUSED`, then, as `dbx-agent` in its own clone,
   `git fetch origin main` and
   `git worktree add --no-track -b <branch> ~/conveyor/worktrees/<branch> origin/main`.
   A failed fetch (network down, GitHub 5xx, WSL woke without network) logs `fetch_failed`
   and leaves the claim pending: the next pass resumes it. A failed `worktree add` halts the
   conveyor (see "When something goes wrong").
8. **Implementer** in the worktree (it first checks that its claim still stands) with `--max-turns`, `--permission-mode dontAsk`,
   an explicit `--allowedTools` list and a wall-clock timeout. It only commits; the last commit
   carries the trailer `Agent-PR: open`.
9. **Push.** The program re-checks `AGENTS_PAUSED` (paused → logs `push_pending` and stops;
   the next pass resumes here), refuses if the trust hash changed during the session, and
   trusts nothing in the worktree: `dbx-agent` writes `git bundle create - refs/heads/<branch>`
   to stdout (at most 512 MiB, 5 min), the program fetches it into `refs/conveyor/<branch>` of
   the main checkout with `fetch.fsckObjects`, resolves that ref to a sha, checks the trailer on
   that commit, and pushes `git push --no-verify <sha>:refs/heads/<branch>`
   to the fixed URL `https://github.com/KurbatovIvann/Dropbox-python.git` with hooks and
   fsmonitor off (never `main`). A push timeout is a refused push. The agent-pr relay opens
   the draft PR.
10. **Outcome.** Waits up to `pr_wait_s` for the PR and logs the outcome. Without a PR, a small
   report session (Linear write tools only) adds `needs-human` with one handoff comment that
   names the reason (fixed wording and the CLI's result type, never session output). It writes
   nothing if the issue already has `needs-human` or a handoff newer than the claim.

A second pass started while one runs exits at once (lock file `conveyor.lock`).
`make conveyor-trust` records the current hash after a reviewed change (step 2).
`make conveyor-dry-run` reads the open agent PRs and prints which roles it would run and which
PRs it would mark ready, then runs only the read-only pick session and prints what it would
claim; it writes nothing, not even the run log, and ignores the idle back-off. Linear sessions always run
with `--permission-mode dontAsk`, so their allowlists hold; the Implementer uses the configured
mode (`dontAsk` or `acceptEdits`).

## The timers (DRO-76)

`make conveyor-install` (part of `make conveyor-setup`) writes four systemd **user** units to
`~/.config/systemd/user/` from `scripts/conveyor/systemd/`, filling in the checkout path and a
`PATH` built from where `make`, `uv`, `gh` and `git` live (never the Windows part of WSL's
`PATH`), and enables the two timers:

| Unit | When | Runs |
| -- | -- | -- |
| `dbx-conveyor.timer` → `.service` | every 15 min (`*:0/15`, up to 1 min jitter) | `make conveyor`: one pass |
| `dbx-conveyor-clean.timer` → `.service` | Sundays 03:30 local time | `make conveyor-clean` |

Both timers are `Persistent=true`: after the PC or WSL was off, each runs **once** when systemd
starts again, not once per missed slot. A timer fires only while WSL runs; the installer
enables lingering (`loginctl enable-linger`) so it does not depend on an open terminal. The
service is a `oneshot`, so a pass that is still running when the next slot comes simply makes
systemd skip that slot (and the lock file would stop a second pass anyway). The outer
`TimeoutStartSec=4h` is only a backstop: the program bounds every session itself.

`make conveyor-install` first stops and disables timers from an earlier install, and enables
nothing unless every check and `make conveyor-smoke` passed; it writes no unit and no
variable before that.

**Only reviewed code runs.** The timer runs the checkout as Ivan, with his `gh` login, outside
any sandbox. So every unit has an `ExecStartPre` that refuses to start (the journal says why)
unless the checkout is on `main`, `HEAD` is `origin/main` or behind it, and no tracked file is
changed. The script lives outside the checkout (`~/.local/libexec/dbx-conveyor/preflight.sh`,
copied by the installer), so a checked-out branch cannot change it. Checking out a PR
(`gh pr checkout`) in this checkout therefore stops the conveyor until you switch back; better,
review PRs in another clone or worktree. Run `make conveyor-install` again after a change under
`scripts/conveyor/systemd/`. Settings (`CONVEYOR_*`) for the timer go in a drop-in:
`systemctl --user edit dbx-conveyor.service`, then `[Service]` and `Environment=CONVEYOR_...=...`.

- Status and next run: `systemctl --user list-timers 'dbx-conveyor*'`
- Logs: `journalctl --user -u dbx-conveyor -f` (each pass prints what it did, or why it did
  nothing: `paused`, `cap reached`, `backing off`, `untrusted`, `halted`, ...); the run log
  `~/.local/share/dbx-conveyor/state/runs.jsonl` has the details.
- One pass now: `systemctl --user start dbx-conveyor` (or `make conveyor` in a terminal).
- `not starting: ...` in the journal: the preflight refused (see "Only reviewed code runs");
  `git switch main && git pull --ff-only`, then wait for the next slot.
- Stop and remove the timers: `make conveyor-uninstall` (keeps worktrees, caches, run log).

**After pulling a new `main`.** If the pull changed `scripts/conveyor/`, `scripts/*`, the
`Makefile` or git config, every pass logs `untrusted` until you review the change and run
`make conveyor-trust`. If it changed `scripts/conveyor/systemd/`, also run
`make conveyor-install`.

## Cleaning up

Every worktree holds a full `.venv` and `node_modules` (copy mode, about 1 GB), and the
sessions' uv cache and pnpm store under `~dbx-agent/conveyor/session/` only grow.
`make conveyor-clean` (weekly by timer, or by hand) takes the pass lock, then as `dbx-agent`:

1. removes the worktree and the local branch of every branch the run log shows as `pushed`
   (its work is on GitHub), skipping a pending push or claim;
2. `git worktree prune` in its clone;
3. `uv cache prune` and `pnpm store prune` on the sessions' own cache and store (the session
   environment points `UV_CACHE_DIR` and `npm_config_store_dir` there).

It keeps worktrees of work parked with `needs-human`: remove those by hand once a human has
looked (see "An issue got `needs-human`"). Each run logs `cleaned` with the branches removed.

## The review stage (DRO-75)

merge-policy waits for `qa`, `ai-review` and, from tier high, `security-review` on the PR's
HEAD. The conveyor collects them itself, each from a fresh session that did not write the code
(writer ≠ reviewer, ADR-002). Code: `scripts/conveyor/review.py` (stage) and `pulls.py`
(reading PRs, statuses and the tier; the Steward stage, DRO-77, reuses both).

**Which PRs.** Open PRs into `main` from a `dro-<n>-<slug>` branch of this repository (never a
fork), oldest first, read with Ivan's `gh` (`pulls?state=open`, then
`commits/<HEAD>/statuses`). A verdict counts only if `dropbox-python-agent[bot]` posted it,
that is, if it came through the agent-status relay.

**Security on every tier.** Done-when asks for Security from tier high; the conveyor runs it
on every PR. A commit status belongs to a commit, not to a PR: any workflow run on the same sha
(another PR's own workflow copy, an `on: push` branch workflow) can post a `merge-policy`
status as `github-actions[bot]` with a lower tier, and the conveyor cannot read the Linear risk
label itself (review of #48). One extra session per PR is cheaper than trusting that status;
merge-policy ignores the extra verdict below tier high. The tier (merge-policy's status, raised
by `risk:*` labels, unknown when the PR changes `.github/`) only goes into the prompts.

**Per PR, each pass:**

| HEAD has | The conveyor |
| -- | -- |
| a required verdict missing (`pending` and `error` count as missing) | runs the missing roles, in order QA → Reviewer → Security |
| all required verdicts `success`, PR is a draft | a Linear session with only `get_issue` and `get_project`, or `RetrieveEntities` on the renamed server (fields, never comments, which role sessions can write; with `RetrieveEntities` the prompt is the bound) confirms the issue is In Review without `needs-human` and the project has no `agents-paused` (else the PR backs off for `idle_backoff_s`; counts on the pick cap), then marks it ready for review (GraphQL `markPullRequestReadyForReview`); auto-merge and merge-policy take over |
| nothing missing, some `failure` | logs `steward_needed` once per HEAD and leaves it to the Steward stage (DRO-77); the roles run again only on a new HEAD |
| a verdict relayed by an earlier pass but not shown yet | waits; after `relay_wait_s` it relays the same verdict again, with no new session |

Every missing role runs even after another failed, so the Steward gets all findings in one fix
round. A Steward push or an update-branch makes a new HEAD without statuses, so the roles run
again (merge-policy reads HEAD only). A role that ends without a valid verdict line is retried
on the next pass; after `review_attempts` such sessions on the same HEAD it is left for a human
(`review_stuck`) while the other roles go on. A `SKIPPED` answer is not a failed try; QA
commits the program refused to push are.

**Each role session** is `claude -p --agent qa|reviewer|security` with the same locked
settings as every conveyor session, run as the session user `dbx-agent` (DRO-87), in a fresh
worktree `<worktree_dir>/review/<role>-<branch>` of that user's clone, added at the HEAD sha
itself (never at a ref the session user could move) on the local branch
`conveyor/<role>/<branch>`. That user fetches the PR branch and `main` and removes the worktree
after the session. The session first checks Linear (issue In
Review, no `needs-human`, no `agents-paused`; else `SKIPPED`, and the PR backs off for
`idle_backoff_s`), does its role, leaves one `**Handoff · <Role>**` comment with every finding in
Linear, and ends with `{"verdict": "success"|"failure", "summary": "..."}`. The program
validates that line and relays it: `gh api repos/.../dispatches -f event_type=agent-status ...`,
so the bot posts the status, exactly as in Phase 1.

- **QA** gets the Implementer's tools minus Linear writes other than `save_comment`. For a draft
  the program first adds the `preview` label (DRO-50) and waits up to `preview_wait_s` for
  Vercel's `success` status on HEAD and the preview link in Vercel's PR comment; QA's sandbox may
  then also reach that one preview host. Without a preview QA runs `make e2e` locally. QA
  commits its acceptance tests; the program takes them as a bundle into a private ref of the
  checkout, like the Implementer's branch, checks them there as the owner, and pushes them only
  if they build on HEAD (no
  rewritten history, no merge commit), add at most 20 commits, and every commit on its own
  touches only test paths (`backend/tests/`, `web/e2e/`, `scripts/*/tests/`,
  `web/src/**/*.test.ts(x)`; never `conftest.py`, `*.ini`, `*.toml`, `*.cfg`, `*.pth` or
  `*.config.*`) and adds no symlink or submodule. It
  pushes by sha without force, so a branch that moved meanwhile rejects it. The later roles and
  every verdict then go on the new HEAD.
A `failure` from any role, Security on a low or medium tier included, goes to the Steward like
any other red verdict: the PR is not marked ready until every verdict on HEAD is `success`.

- **Reviewer** and **Security** are read-only: `Read`, `Grep`, `Glob`, `git diff|log|show|status`
  and Linear reads plus `save_comment`. They never run `make` or the PR's code.

The review stage has its own daily cap (`daily_review_cap`); a PR is reviewed only if all its
missing roles fit. `AGENTS_PAUSED` is read again before each role and before every GitHub
write: the `preview` label, QA's push, each relay and marking ready. Sessions' git runs with
`gc.auto=0` and `maintenance.auto=false`, so no detached maintenance outlives a session and
rewrites `.git` while the host scans it.

## Steward stage (DRO-77)

After the review stage (DRO-75) and before the pick, each pass fixes at most one red agent PR.
It reads every open PR from a `dro-<n>-*` branch of this repository into `main` with Ivan's
`gh` (head sha, commit statuses, labels; check runs only when needed) and, oldest first,
applies this table:

| On HEAD | Action |
| -- | -- |
| critical by ANY source: label `risk:critical`, a changed file (a rename under both names) on origin/main's critical paths (`.github/CODEOWNERS` anchored paths and `policy/tiers.yml` critical globs), or ANY `merge-policy` status on HEAD, older ones included, from anyone, saying `Tier critical`; or unknown: changed files not listed, no `merge-policy` status naming a tier, main's two files unreadable or holding a rule the reader cannot translate; `needs-human` label, fork or other branch | skip |
| any of `qa`, `ai-review`, `security-review` from the relay's bot is missing (all three on every tier) | skip: the review stage collects it first |
| a verdict is `failure` | fix round 1 or 2 |
| a verdict is `failure` after round 2, or CI red after 2 CI-only fixes on this PR | a Linear-only session adds `needs-human` with one concrete question; the PR gets `needs-human` |
| all verdicts `success`, a github-actions check run `failure`/`timed_out` | CI fix, not a fix round |
| two attempts on this HEAD ended without a result (worktree failures, a crashed process) | report `needs-human` once |
| anything else (CI pending or green) | skip |

The round is one more than the highest of the PR's `fix-round-*` label and the rounds the run
log shows as pushed for that PR, so a lost label cannot give a third round; Linear may be one
round ahead (the session reads it; the higher wins).

A fix runs `claude -p --agent steward` (Implementer tools, sandbox and limits, no GitHub) in a
fresh worktree at the PR head (`<worktree_dir>/review/steward-<branch>`, local branch
`conveyor/steward/<branch>`). The prompt carries the red statuses, failing check annotations
and the PR reviews and comments of write-access authors (as data; a `findings` tag inside them
is defused); the session reads the QA/Reviewer/Security handoffs in Linear, adds
`fix-round-<n>` to the issue, makes exactly one commit, posts one `**Handoff · Steward**`, and
ends with `FIXED fix-round-<n>` (CI: `FIXED`), `NEEDS_HUMAN`, `SKIPPED` or `PAUSED`.

Before any push the program checks, from the main checkout with pinned diff options, that the
new tip builds on the PR head with exactly one commit and no merge, and refuses (with a fixed
reason and `needs-human`) if the commit:

- changes anything outside the allowlist: application code (`backend/dbx/**/*.py`,
  `web/src/**/*.{ts,tsx,css}` except `web/src/test/`, `routeTree.gen.ts` and `*.d.ts`) and
  NEW test files (`backend/tests/**/test_*.py`, `web/src/**/*.test.{ts,tsx}`,
  `web/e2e/**/*.spec.ts`). Config, build, migration, agent and CI files are never the
  Steward's; the report names protected paths (`.github/`, `.claude/`, `Makefile`, main's
  CODEOWNERS paths, ...) by name;
- touches a path with a segment that starts with `.`, or an unusual name (anything but
  letters, digits and `_.@+/-`);
- changes, renames or deletes an existing test file;
- adds a skip, xfail, only, todo or deselect mark anywhere (`mark.skip`, `pytest.skip`,
  `it.skipIf`, `describe.only`, `xit`, `collect_ignore`, `pytestmark`) or a test-environment
  probe (`_pytest`, `PYTEST_CURRENT_TEST`, `sys.modules`, `VITEST`, `import.meta.vitest`).

Then, right before the push, it re-reads `AGENTS_PAUSED` and the PR (still open, same head,
no new `needs-human` or `fix-round` label, not critical) and pushes exactly the checked sha as
a fast-forward of the PR head (no force: GitHub rejects it if the branch moved). If the PR is
closed or its head moved, the fix is dropped quietly (the new head gets its own turn); if the
PR cannot be read, the try is retried on a later pass; if a label or the tier changed, the PR
gets a report and goes to a human. It adds
`fix-round-<n>` to the PR; if that label fails, the PR goes to a human (the run log still
counts the round). A refused fix gets a report that voids the session's handoff. The new HEAD
has no verdicts, so the review stage runs the roles again on a later pass.

Each `(PR, head sha)` is handled once (`steward_done`). A pause does not use up the HEAD; after
the `agents-paused` label stopped a session, that PR backs off for `idle_backoff_s`. Steward
sessions (fix, report, limit) have their own daily cap and ignore the idle-pick back-off. A
Steward run that did its work ends the pass; one that failed hands the PR to a human and the
pass goes on to the pick. `make conveyor-dry-run` prints the PR it would fix. The Steward never
merges, never rebases and never lowers a risk label. A PR that conflicts with `main` needs a
human: the Steward may not merge `main` into it.

## Setup on WSL

`make conveyor-setup` runs all of this. The steps, for when one of them needs a repeat:

- **git 2.29 or newer** (host git uses `fetch --no-auto-maintenance`); Ubuntu 24.04 ships 2.43.

### Session user (once)

1. `make conveyor-session-user` (asks for Ivan's sudo password). Safe to run again. It installs
   `bubblewrap` and `socat`, creates `dbx-agent` (locked password, no sudo, not in `docker` or
   Ivan's group), takes all access for others off Ivan's home (`chmod o-rwx`), adds `/etc/sudoers.d/dbx-conveyor`
   (`kurba ALL=(dbx-agent) NOPASSWD: ALL`), sets `umask=077` for the Windows drives in
   `/etc/wsl.conf`, and installs for `dbx-agent` only: uv with Python 3.13, Node 22
   (checksum-checked) with corepack, the `claude` CLI, a clone of the public repository and the
   Linear MCP server.
2. `sudo -iu dbx-agent claude`, then `/login`, then `/mcp` → `linear` → Authenticate, then exit.
3. If step 1 printed "WSL settings changed": `wsl --shutdown` in Windows PowerShell, reopen WSL.
4. `make conveyor-dry-run`. It runs the isolation probe first and names anything still open
   (for example "dbx-agent can enter the owner's home"); fix that and run it again.

The probe, run as `dbx-agent` before every pass (dry run included), fails the pass if that user
can enter Ivan's home, write the checkout or the state dir, read `~/.config/gh`, `~/.ssh` or
`~/.claude` of Ivan, has a `gh` or SSH credential of its own, can write the Docker socket, can
use `sudo`, or can enter a Windows drive under `/mnt`; or if `dbx-agent` is root or Ivan. After
every session the program kills every leftover `dbx-agent` process.

**WSL interop (accepted risk, Ivan 2026-12-14).** With interop on, any Linux user can run a
Windows `.exe` as Ivan's Windows user, so a hijacked session that writes such a file could
leave the `dbx-agent` boundary; only the Bash sandbox stands in front of it. Ivan chose to keep
interop. To close it: `sudo bash scripts/conveyor/setup-session-user.sh --disable-interop`
(then `code .`, `explorer.exe` and Windows credential helpers stop working from WSL), restart
WSL, and set `CONVEYOR_ALLOW_WSL_INTEROP=false` so a pass refuses while interop is on.

### Ivan's side

- `claude` signed in as `dbx-agent`, and `sudo -iu dbx-agent claude mcp list` shows the Linear
  server connected (step 2 above). Ivan's own `claude` is not used by the conveyor.
- `gh` and git signed in as Ivan (read the variable, push, look up the PR); `uv` on PATH.
  Host git pushes over https to a fixed URL, never SSH: run `gh auth setup-git` once so git
  gets an https credential for github.com, then check it with
  `git push --dry-run https://github.com/KurbatovIvann/Dropbox-python.git HEAD:refs/heads/conveyor-smoke`.
- `git config user.name` / `user.email` set in the checkout: sessions commit with them
  (passed as environment variables).
- The Claude Code sandbox needs `bubblewrap` and `socat` (installed by step 1 above); without
  them every session refuses to start.
- Sessions use `~dbx-agent/conveyor/session/gh-empty` as an empty `GH_CONFIG_DIR`.
- **Smoke test before enabling the timer:** `make conveyor-smoke`, as Ivan; `make
  conveyor-install` runs it itself and enables nothing if it fails. It runs
  the isolation probe, makes a throwaway worktree in `dbx-agent`'s clone, starts one real
  sandboxed Implementer session as `dbx-agent` (exactly as the conveyor does: `sudo`, `env -i`,
  the locked `--settings`) that runs `make check-fast` and commits, then exports and fetches
  that commit through the bundle checks. It pushes nothing and removes the worktree, branch and
  private ref. It prints `smoke test passed`, or what failed. If a tool is not found, check
  `toolchain_dirs` against where the setup script installed it.
- `~dbx-agent/.claude/settings.json` must not hold broad allow rules (for example `Bash(*)`):
  under `dontAsk` they add to each session's `--allowedTools`.
- Run from a clean checkout of `main` (`repo_dir`); worktrees live outside it.

## Settings (`CONVEYOR_*`, all optional)

| Variable | Default | Meaning |
| -- | -- | -- |
| `CONVEYOR_REPO_DIR` | the checkout the code runs from | Where sessions 1 and 3 and `git worktree add` run |
| `CONVEYOR_SESSION_USER` | `dbx-agent` | Linux user every session runs as; root and Ivan's own user are refused |
| `CONVEYOR_SESSION_HOME` | `/home/<session user>` | Its home: clone at `conveyor/repo`, worktrees at `conveyor/worktrees`, caches at `conveyor/session` |
| `CONVEYOR_ALLOW_WSL_INTEROP` | `true` | `false`: refuse to run while WSL interop is on |
| `CONVEYOR_STATE_DIR` | `~/.local/share/dbx-conveyor/state` | `runs.jsonl` and `conveyor.lock` |
| `CONVEYOR_DAILY_SESSION_CAP` | `9` | Work sessions (claim, implement, report) per day |
| `CONVEYOR_DAILY_PICK_CAP` | `40` | Read-only sessions (pick, resume check) per day |
| `CONVEYOR_TIMEZONE` | `Europe/Kyiv` | Where a "day" for the caps starts and ends (IANA name) |
| `CONVEYOR_DAILY_STEWARD_CAP` | `6` | Steward sessions (fix, report, limit) per day |
| `CONVEYOR_IDLE_BACKOFF_S` | `3540` | Pause after a pick that found nothing |
| `CONVEYOR_PICK_MAX_TURNS` | `30` | `--max-turns` for the pick and report sessions |
| `CONVEYOR_PICK_TIMEOUT_S` | `600` | Wall-clock limit for the pick and report sessions |
| `CONVEYOR_MAX_TURNS` | `200` | `--max-turns` for the Implementer |
| `CONVEYOR_TIMEOUT_S` | `10800` | Wall-clock limit for the Implementer |
| `CONVEYOR_PR_WAIT_S` | `300` | How long to wait for the relay to open the PR |
| `CONVEYOR_DAILY_REVIEW_CAP` | `12` | Role sessions (QA, Reviewer, Security) per day |
| `CONVEYOR_REVIEW_MAX_TURNS` | `120` | `--max-turns` for each role session |
| `CONVEYOR_REVIEW_TIMEOUT_S` | `3600` | Wall-clock limit for each role session |
| `CONVEYOR_PREVIEW_WAIT_S` | `900` | How long to wait for a draft's preview before QA runs without it |
| `CONVEYOR_RELAY_WAIT_S` | `1200` | After this, a relayed verdict that never showed up is relayed again |
| `CONVEYOR_REVIEW_ATTEMPTS` | `2` | Role sessions per HEAD that may end without a verdict |
| `CONVEYOR_PERMISSION_MODE` | `dontAsk` | `dontAsk` or `acceptEdits`; bypass and auto are refused |
| `CONVEYOR_IMPLEMENT_TOOLS` | see `config.py` | Comma-separated `--allowedTools` for the Implementer; `*`, bare `Bash`, `gh` and MCP wildcards are refused |
| `CONVEYOR_CLAUDE_BIN` | `claude` | Path to the CLI |

## Run log

`runs.jsonl` holds one JSON object per line: `paused`, `trusted`, `untrusted`, `unsafe` (the
isolation probe's findings), `session_start` and `session_end` (stage
`pick|check|claim|implement|report|qa|review|security`, outcome `success|failure|timeout|max_turns`, session id, turns,
seconds), `pick_answer` (`none|claim|invalid|skipped|paused`), `claimed`, `fetch_failed`, `worktree_failed`, `push_pending`,
`halted`, `cleaned`, `pushed`, `push_refused` (with the local git detail), `outcome` (PR URL or null), `needs_human`,
`needs_human_failed`. The review stage adds `preview_labelled`, `tests_pushed`,
`tests_push_refused`, `verdict` (PR, HEAD, context, state, summary), `relay_failed`,
`verdict_invalid`, `review_skipped`, `review_stuck`, `review_refused`,
`review_worktree_failed`, `steward_needed`, `ready_held`, `marked_ready` and `ready_failed`.
The Steward adds `steward_attempt`, `steward_retry`, `steward_worktree_failed`,
`steward_pushed`, `steward_done` (result and, for a refused push, the reasons and file names)
and `label_failed`; its sessions log stage `steward|steward-report|steward-limit` with the PR
number. Linear only ever gets fixed wording, never git or session output.

## Known limits

`scripts/conveyor/` is a critical path (CODEOWNERS, `policy/tiers.yml`): a PR that widens its
caps, modes or allowlists needs the code owner's merge.

**Separate user, not a VM.** The `--allowedTools` list is not a boundary (`uv run`, `make`,
`pnpm exec` and git aliases run anything); the `dbx-agent` user is. A session can do anything
`dbx-agent` can: read its own Claude and Linear sign-in (the Bash sandbox hides them from
commands, but the `claude` process holds them), use the network from the `claude` process, and
change its own clone. It cannot read Ivan's `gh` token, SSH keys or Claude sign-in, or change
what Ivan's git runs. A Linux kernel escalation, or WSL interop (above), would cross it.

**Session clone.** `dbx-agent`'s clone is untrusted: sessions can change its refs and config.
The program re-syncs it to `origin/main` before each pass and only ever reads one branch out of
it as a bundle. Ivan's checkout gets only `refs/conveyor/<branch>` (deleted after the push).

**One session per worktree.** A worktree serves exactly one session (`worktree add -b`
refuses an existing branch or path), and Linear sessions run in the clone, freshly reset. Keep
both: a later session started in a worktree would load the settings, `.mcp.json` and agent
definitions the earlier one could edit.

**Review findings live in Linear.** Role sessions hold no GitHub credential, so findings go to
the Linear handoff comment, not to inline PR comments. Linear's `PostComment` tool can also
comment on pull requests that Linear syncs to GitHub; only the appended system prompt
(`LINEAR_RULE`) limits it to the given issue, a prompt-only limit; the status description carries a one-line
summary. Agent files `reviewer.md` and `security.md` limit Bash with a hook, and hooks are off
in conveyor sessions: there the `--allowedTools` list (git read commands only) and the sandbox
are the limit. The verdict is a model's judgement of untrusted code; merge-policy, CODEOWNERS
and human merges of critical PRs stay the hard gates.

**Previews behind Vercel Authentication.** If the preview answers with a Vercel login page, QA's
e2e run cannot use it and falls back to a local `make e2e`; QA says so in its handoff.

**Linear as an outlet.** Linear tools run in the CLI process, outside the sandbox: anything a
session can read (its worktree and home files not on the deny lists) could be posted to Linear.

## When something goes wrong

- **Stop everything:** add the project label `agents-paused` in Linear, or set `AGENTS_PAUSED`
  to `true` (`gh variable set AGENTS_PAUSED --body true`). A running session is not
  interrupted; kill it with `sudo -u dbx-agent pkill -KILL -U dbx-agent`. A label-only pause
  costs at most one read-only session per back-off period (an idle answer). To stop the timer
  itself: `make conveyor-uninstall`.
- **`cap reached` in the journal:** normal; the conveyor starts again after midnight Kyiv time.
  To see today's count: `grep session_start ~/.local/share/dbx-conveyor/state/runs.jsonl | tail`.
- **`fetch_failed`:** `dbx-agent` could not fetch `main` (network). Nothing to do: the claim
  stays pending and the next pass with network resumes it.
- **An issue got `needs-human`:** read the handoff comment and the matching `session_end` line,
  fix the issue or the environment, undo the claim (assignee, claim comment, In Progress → Todo,
  `sudo -u dbx-agent git -C ~dbx-agent/conveyor/repo worktree remove --force <path>` and
  `... branch -D <branch>`), then remove `needs-human`.
- **`untrusted` with "cannot read":** a file the trust latch covers is unreadable (for example
  a `chmod 000` `config.worktree`). Fix its permissions, check why it changed, then run
  `make conveyor-trust`.
- **"the session user is not isolated":** the message lists what the probe found; fix it (most
  often re-run `make conveyor-session-user`) and run `make conveyor-dry-run`.
- **Exit 2:** a setting is missing or unsafe; the message names it.
- **`halted`:** `dbx-agent` could not create a worktree in its clone (`worktree_failed`; a
  failed fetch of `main` does not halt), so every later claim would fail the same way. The conveyor refuses every pass until `make conveyor-trust`. Read
  `<state_dir>/halted`, fix `dbx-agent`'s clone (or delete it and re-run `make conveyor-session-user`) (and handle the parked issue as for `needs-human`),
  then trust.
- **`untrusted` with a symlink, alternates or unreadable directory in `.git`:** something
  planted it (`dbx-agent` cannot write there, so suspect the isolation and check the probe). Do not run `make conveyor-trust` (it refuses anyway). Look where the link
  points (`ls -l`) and whether anything was written there, delete it, then pause the agents and
  review the last session's worktree before the next pass.
