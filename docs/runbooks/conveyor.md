# Runbook: the conveyor

Owner: Ivan (the conveyor runs on his WSL with his `gh` and `claude` sign-ins). Source: DRO-74
(one pass). The systemd timer, caps and the full runbook come with DRO-76.

The conveyor holds **no secret**. Every Linear read and write happens inside a `claude` session
through the Linear MCP server of Ivan's signed-in CLI; the program itself only handles the lock,
the session cap, `AGENTS_PAUSED`, worktrees, the push, timeouts and the run log.

**Trust split.** Sessions run without GitHub credentials: no `GH_TOKEN`/`GITHUB_TOKEN`, no SSH
agent, an empty `GH_CONFIG_DIR`, a git config with only the author, and no credential helper.
They get no `gh` tool. Only the program, outside any session, uses Ivan's `gh` and git
credentials: to read `AGENTS_PAUSED`, push the claimed branch and look up its PR. Every session
also gets `--settings` that disable bypass and auto mode, so no settings file can widen it.

## What one pass does

`make conveyor` runs `python -m conveyor` once (`scripts/conveyor/`):

1. **Kill switch.** Reads the repository variable `AGENTS_PAUSED` with the local `gh`
   (`gh api repos/KurbatovIvann/Dropbox-python/actions/variables/AGENTS_PAUSED`). Unless it reads
   `false`, the pass prints why and exits without any write. **The variable must exist and be
   `false`**: missing or unreadable counts as paused. The Linear label `agents-paused` is checked
   by each session before any Linear write.
2. **Budgets.** Work sessions (claim, implement, report) have a daily cap, and a pass needs
   room for all three. Pick sessions have their own cap, and after a pick that found nothing
   the next passes back off for `idle_backoff_s`, so idle polls cannot use up the day.
3. **Resume.** If an earlier pass claimed an issue and then stopped on the kill switch, this
   pass continues with that issue (step 6) instead of picking a new one.
4. **Pick** (read-only session, `claude -p --agent implementer`, Linear read tools only). It
   names the next eligible issue per Agent conventions §3 (Todo, `agent-ready`, no
   `needs-human`, no assignee or claim comment, blockers Done, fewer than two In Progress).
   Its final line is `NONE` or `{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}`; the program
   validates both strictly. A bad answer stops the pass; nothing was written.
5. **Claim** (session with Linear `save_issue`/`save_comment` only). Re-checks eligibility and
   the `agents-paused` label, moves exactly that issue to In Progress, assigns itself and posts
   `**Claim · Implementer** · branch dro-<n>-<slug>`; answers `CLAIMED` or `SKIPPED`. Any other
   ending goes to a human (step 9), because the program already knows the issue.
6. **Worktree.** Re-checks `AGENTS_PAUSED`, then
   `git worktree add -b <branch> <worktree_dir>/<branch> origin/main`.
7. **Implementer** in the worktree with `--max-turns`, `--permission-mode dontAsk`,
   an explicit `--allowedTools` list and a wall-clock timeout. It only commits; the last commit
   carries the trailer `Agent-PR: open`.
8. **Push.** The program re-checks `AGENTS_PAUSED`, refuses if any git config or hook file
   changed during the session (hash of the repo config, `~/.gitconfig`, `.git/hooks`), checks
   that HEAD is on the claimed branch with the trailer, then runs
   `git push --no-verify origin refs/heads/<branch>:refs/heads/<branch>` (never `main`). The
   agent-pr relay opens the draft PR.
9. **Outcome.** Waits up to `pr_wait_s` for the PR and logs the outcome. Without a PR, a small
   report session (Linear write tools only) adds `needs-human` with one handoff comment that
   names the reason (fixed wording and the CLI's result type, never session output). It writes
   nothing if the issue already has `needs-human` or a handoff newer than the claim.

A second pass started while one runs exits at once (lock file `conveyor.lock`).
`make conveyor-dry-run` runs only the read-only pick session and prints what it would claim; it
writes nothing, not even the run log, and ignores the idle back-off. Linear sessions always run
with `--permission-mode dontAsk`, so their allowlists hold; the Implementer uses the configured
mode (`dontAsk` or `acceptEdits`).

## Setup on WSL

- `claude` signed in as Ivan, and `claude mcp list` shows the Linear server connected.
- `gh` and git signed in as Ivan (read the variable, push, look up the PR); `uv` on PATH.
- `git config user.name` / `user.email` set in the checkout: sessions commit with them.
- `~/.claude/settings.json` must not hold broad allow rules (for example `Bash(*)`): under
  `dontAsk` they add to each session's `--allowedTools`.
- Run from a clean checkout of `main` (`repo_dir`); worktrees live outside it.

## Settings (`CONVEYOR_*`, all optional)

| Variable | Default | Meaning |
| -- | -- | -- |
| `CONVEYOR_REPO_DIR` | the checkout the code runs from | Where sessions 1 and 3 and `git worktree add` run |
| `CONVEYOR_WORKTREE_DIR` | `~/.local/share/dbx-conveyor/worktrees` | One worktree per issue |
| `CONVEYOR_STATE_DIR` | `~/.local/share/dbx-conveyor/state` | `runs.jsonl` and `conveyor.lock` |
| `CONVEYOR_DAILY_SESSION_CAP` | `9` | Work sessions (claim, implement, report) per UTC day |
| `CONVEYOR_DAILY_PICK_CAP` | `40` | Pick sessions per UTC day |
| `CONVEYOR_IDLE_BACKOFF_S` | `3600` | Pause after a pick that found nothing |
| `CONVEYOR_PICK_MAX_TURNS` | `30` | `--max-turns` for the pick and report sessions |
| `CONVEYOR_PICK_TIMEOUT_S` | `600` | Wall-clock limit for the pick and report sessions |
| `CONVEYOR_MAX_TURNS` | `200` | `--max-turns` for the Implementer |
| `CONVEYOR_TIMEOUT_S` | `10800` | Wall-clock limit for the Implementer |
| `CONVEYOR_PR_WAIT_S` | `300` | How long to wait for the relay to open the PR |
| `CONVEYOR_PERMISSION_MODE` | `dontAsk` | `dontAsk` or `acceptEdits`; bypass and auto are refused |
| `CONVEYOR_IMPLEMENT_TOOLS` | see `config.py` | Comma-separated `--allowedTools` for the Implementer; `*`, bare `Bash`, `gh` and MCP wildcards are refused |
| `CONVEYOR_CLAUDE_BIN` | `claude` | Path to the CLI |

## Run log

`runs.jsonl` holds one JSON object per line: `paused`, `session_start` and `session_end` (stage
`pick|claim|implement|report`, outcome `success|failure|timeout|max_turns`, session id, turns,
seconds), `pick_answer` (`none|claim|invalid`), `claimed`, `pushed`, `push_refused`, `outcome` (PR URL or null),
`needs_human`, `needs_human_failed`.

## Known limit

`scripts/conveyor/` is a critical path (CODEOWNERS, `policy/tiers.yml`): a PR that widens its
caps, modes or allowlists needs the code owner's merge.

The allowlist is not a sandbox: `uv run`, `make`, `pnpm exec` and git aliases can run any
command as Ivan's user, which can still read files such as `~/.config/gh/hosts.yml`. Removing
credentials from the environment and pushing from the program stops the default paths; running
Bash in the Claude Code sandbox (deny `~/.config/gh`, `~/.claude`, `~/.ssh`; network only to
package registries) is the follow-up.

## When something goes wrong

- **Stop everything:** add the project label `agents-paused` in Linear, or set `AGENTS_PAUSED`
  to `true`. A running session is not interrupted; kill it with `pkill -f "claude -p"`.
- **An issue got `needs-human`:** read the handoff comment and the matching `session_end` line,
  fix the issue or the environment, undo the claim (assignee, claim comment, In Progress → Todo,
  `git worktree remove` and delete the branch), then remove `needs-human`.
- **Exit 2:** a setting is missing or unsafe; the message names it.
