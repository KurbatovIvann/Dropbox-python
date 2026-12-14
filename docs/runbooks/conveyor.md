# Runbook: the conveyor

Owner: Ivan (the conveyor runs on his WSL with his `gh` and `claude` sign-ins). Source: DRO-74
(one pass). The systemd timer, caps and the full runbook come with DRO-76.

The conveyor holds **no secret**. Every Linear read and write happens inside a `claude` session
through the Linear MCP server of Ivan's signed-in CLI; the program itself only handles the lock,
the session cap, `AGENTS_PAUSED`, worktrees, timeouts and the run log.

## What one pass does

`make conveyor` runs `python -m conveyor` once (`scripts/conveyor/`):

1. **Kill switch.** Reads the repository variable `AGENTS_PAUSED` with the local `gh`
   (`gh api repos/KurbatovIvann/Dropbox-python/actions/variables/AGENTS_PAUSED`). Unless it reads
   `false`, the pass prints why and exits without any write. **The variable must exist and be
   `false`**: missing or unreadable counts as paused. The Linear label `agents-paused` is checked
   by each session before any Linear write.
2. **Session cap.** A pass needs two free sessions (pick and implement) under the daily cap
   (sessions started today, UTC, counted from the run log).
3. **Pick and claim** (session 1, `claude -p --agent implementer`, Linear tools only). The
   session takes the next eligible issue per Agent conventions §3 (Todo, `agent-ready`, no
   `needs-human`, no assignee or claim comment, blockers Done, fewer than two In Progress),
   moves it to In Progress, assigns itself and posts `**Claim · Implementer** · branch
   dro-<n>-<slug>`. Its final line is `NONE` or `{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}`;
   the program validates both strictly and stops on anything else.
4. **Worktree.** Re-checks `AGENTS_PAUSED`, then
   `git worktree add -b <branch> <worktree_dir>/<branch> origin/main`.
5. **Implementer** (session 2) in the worktree with `--max-turns`, `--permission-mode dontAsk`,
   an explicit `--allowedTools` list and a wall-clock timeout. It opens the PR through the
   `Agent-PR: open` relay (agent-pr.yml).
6. **Outcome.** Waits up to `pr_wait_s` for the PR and logs the outcome. Without a PR, a small
   report session (Linear write tools only) adds `needs-human` with one handoff comment that
   names the reason.

A second pass started while one runs exits at once (lock file `conveyor.lock`).
`make conveyor-dry-run` runs the pick session with **read-only** Linear tools (the allowlist has
no write tool) and prints what it would claim; it writes nothing, not even the run log.

## Setup on WSL

- `claude` signed in as Ivan, and `claude mcp list` shows the Linear server connected.
- `gh` signed in as Ivan (reads the variable, looks up the PR); `uv` on PATH.
- Run from a clean checkout of `main` (`repo_dir`); worktrees live outside it.

## Settings (`CONVEYOR_*`, all optional)

| Variable | Default | Meaning |
| -- | -- | -- |
| `CONVEYOR_REPO_DIR` | the checkout the code runs from | Where sessions 1 and 3 and `git worktree add` run |
| `CONVEYOR_WORKTREE_DIR` | `~/.local/share/dbx-conveyor/worktrees` | One worktree per issue |
| `CONVEYOR_STATE_DIR` | `~/.local/share/dbx-conveyor/state` | `runs.jsonl` and `conveyor.lock` |
| `CONVEYOR_DAILY_SESSION_CAP` | `6` | `claude` sessions per UTC day |
| `CONVEYOR_PICK_MAX_TURNS` | `30` | `--max-turns` for the pick and report sessions |
| `CONVEYOR_PICK_TIMEOUT_S` | `600` | Wall-clock limit for the pick and report sessions |
| `CONVEYOR_MAX_TURNS` | `200` | `--max-turns` for the Implementer |
| `CONVEYOR_TIMEOUT_S` | `10800` | Wall-clock limit for the Implementer |
| `CONVEYOR_PR_WAIT_S` | `180` | How long to wait for the relay to open the PR |
| `CONVEYOR_PERMISSION_MODE` | `dontAsk` | `dontAsk`, `acceptEdits` or `auto`; bypass is refused |
| `CONVEYOR_IMPLEMENT_TOOLS` | see `config.py` | Comma-separated `--allowedTools` for the Implementer |
| `CONVEYOR_CLAUDE_BIN` | `claude` | Path to the CLI |

## Run log

`runs.jsonl` holds one JSON object per line: `paused`, `session_start` and `session_end` (stage
`pick|implement|report`, outcome `success|failure|timeout|max_turns`, session id, turns,
seconds), `claimed`, `pick_invalid`, `outcome` (PR URL or null), `needs_human`,
`needs_human_failed`.

## When something goes wrong

- **Stop everything:** add the project label `agents-paused` in Linear, or set `AGENTS_PAUSED`
  to `true`. A running session is not interrupted; kill it with `pkill -f "claude -p"`.
- **`pick_invalid`:** the pick session may have claimed an issue without naming it. Look for an
  In Progress issue with a fresh claim comment and no worktree, and undo the claim.
- **An issue got `needs-human`:** read the handoff comment and the matching `session_end` line,
  fix the issue or the environment, undo the claim (assignee, claim comment, In Progress → Todo,
  `git worktree remove` and delete the branch), then remove `needs-human`.
- **Exit 2:** a setting is missing or unsafe; the message names it.
