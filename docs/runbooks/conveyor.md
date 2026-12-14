# Runbook: the conveyor

Owner: Ivan (the conveyor runs on his WSL with his `gh` and `claude` sign-ins). Source: DRO-74
(one pass). The systemd timer, caps and the full runbook come with DRO-76.

The conveyor holds **no secret**. Every Linear read and write happens inside a `claude` session
through the Linear MCP server of Ivan's signed-in CLI; the program itself only handles the lock,
the session cap, `AGENTS_PAUSED`, worktrees, the push, timeouts and the run log.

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
  caches under `<state_dir>-session/` (`UV_CACHE_DIR`, the pnpm store, `COREPACK_HOME`,
  `XDG_CACHE_HOME`, with copy instead of hardlinks); the network reaches only `pypi.org`,
  `files.pythonhosted.org` and `registry.npmjs.org`.

Host git pins `GIT_DIR`/`GIT_COMMON_DIR` to the checkout's `.git`, fetches and pushes the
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
   room for all three. Pick sessions have their own cap, and after a pick that found nothing
   or a claim that answered `SKIPPED`, the next passes back off for `idle_backoff_s`, so idle
   polls cannot use up the day.
4. **Resume.** If an earlier pass stopped on the kill switch after the Implementer finished
   (`push_pending`), this pass first runs a read-only check session (does the claim still
   stand: In Progress, claim comment, no `needs-human`), re-reads `AGENTS_PAUSED`, and then
   goes to the push (step 9). If the claim is gone it pushes nothing; if either kill switch is
   on (label or variable) the push stays pending, and a label pause backs off like an idle pick. If it stopped after the
   claim, it continues at the worktree (step 7). A claim is never left without its work.
5. **Pick** (read-only session, `claude -p --agent implementer`, Linear read tools only). It
   names the next eligible issue per Agent conventions §3 (Todo, `agent-ready`, no
   `needs-human`, no assignee or claim comment, blockers Done, fewer than two In Progress).
   Its final line is `NONE` or `{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}`; the program
   validates both strictly. A bad answer stops the pass; nothing was written.
6. **Claim.** The program re-checks `AGENTS_PAUSED`, then a session with only Linear `save_issue`/`save_comment` re-checks eligibility and
   the `agents-paused` label, moves exactly that issue to In Progress, assigns itself and posts
   `**Claim · Implementer** · branch dro-<n>-<slug>`; answers `CLAIMED` or `SKIPPED`. Any other
   ending goes to a human (step 10), because the program already knows the issue.
7. **Worktree.** Re-checks `AGENTS_PAUSED`, fetches `main` from the fixed https URL (host git
   never runs auto gc or maintenance: `gc.auto=0`, `maintenance.auto=false`,
   `--no-auto-maintenance`, because a detached gc would outlive the pass), then
   `git -c core.hooksPath=/dev/null -c core.fsmonitor=false worktree add --no-track -b <branch> <worktree_dir>/<branch> origin/main`.
8. **Implementer** in the worktree (it first checks that its claim still stands) with `--max-turns`, `--permission-mode dontAsk`,
   an explicit `--allowedTools` list and a wall-clock timeout. It only commits; the last commit
   carries the trailer `Agent-PR: open`.
9. **Push.** The program re-checks `AGENTS_PAUSED` (paused → logs `push_pending` and stops;
   the next pass resumes here), refuses if the trust hash changed during the session, and
   trusts nothing in the worktree: from the main checkout it resolves `refs/heads/<branch>` to a
   sha, checks the trailer on that commit, and pushes `git push --no-verify <sha>:refs/heads/<branch>`
   to the fixed URL `https://github.com/KurbatovIvann/Dropbox-python.git` with hooks and
   fsmonitor off (never `main`). A push timeout is a refused push. The agent-pr relay opens
   the draft PR.
10. **Outcome.** Waits up to `pr_wait_s` for the PR and logs the outcome. Without a PR, a small
   report session (Linear write tools only) adds `needs-human` with one handoff comment that
   names the reason (fixed wording and the CLI's result type, never session output). It writes
   nothing if the issue already has `needs-human` or a handoff newer than the claim.

A second pass started while one runs exits at once (lock file `conveyor.lock`).
`make conveyor-trust` records the current hash after a reviewed change (step 2).
`make conveyor-dry-run` runs only the read-only pick session and prints what it would claim; it
writes nothing, not even the run log, and ignores the idle back-off. Linear sessions always run
with `--permission-mode dontAsk`, so their allowlists hold; the Implementer uses the configured
mode (`dontAsk` or `acceptEdits`).

## Setup on WSL

- `claude` signed in as Ivan, and `claude mcp list` shows the Linear server connected.
- `gh` and git signed in as Ivan (read the variable, push, look up the PR); `uv` on PATH.
  Host git pushes over https to a fixed URL, never SSH: run `gh auth setup-git` once so git
  gets an https credential for github.com, then check it with
  `git push --dry-run https://github.com/KurbatovIvann/Dropbox-python.git HEAD:refs/heads/conveyor-smoke`.
- `git config user.name` / `user.email` set in the checkout: sessions commit with them
  (passed as environment variables).
- The Claude Code sandbox needs `bubblewrap` and `socat` on WSL2
  (`sudo apt install bubblewrap socat`); without them every session refuses to start.
- Sessions use `<state_dir>-session/gh-empty` as an empty `GH_CONFIG_DIR`.
- **Smoke test before enabling the timer (DRO-76).** On WSL, with a throwaway branch, run one
  sandboxed session by hand from a worktree: `claude -p "run make check-fast, then commit an
  empty commit" --agent implementer --permission-mode dontAsk --settings "$(PYTHONPATH=scripts
  uv run python -c 'from pathlib import Path; from conveyor.config import Config; from
  conveyor.host import locked_settings, toolchain_dirs; c = Config.from_env(); print(locked_settings(c.repo_dir, c.state_dir, toolchain_dirs()))')"
  --allowedTools "Bash(make:*),Bash(git:*)"`. It must finish `make check-fast` and the commit.
  If a tool is not found, add its install root to the sandbox (`toolchain_dirs`).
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
| `CONVEYOR_DAILY_PICK_CAP` | `40` | Read-only sessions (pick, resume check) per UTC day |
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

`runs.jsonl` holds one JSON object per line: `paused`, `trusted`, `untrusted`, `session_start` and `session_end` (stage
`pick|check|claim|implement|report`, outcome `success|failure|timeout|max_turns`, session id, turns,
seconds), `pick_answer` (`none|claim|invalid|skipped|paused`), `claimed`, `worktree_failed`, `push_pending`,
`halted`, `pushed`, `push_refused` (with the local git detail), `outcome` (PR URL or null), `needs_human`,
`needs_human_failed`. Linear only ever gets fixed wording, never git or session output.

## Known limits

`scripts/conveyor/` is a critical path (CODEOWNERS, `policy/tiers.yml`): a PR that widens its
caps, modes or allowlists needs the code owner's merge.

**Same OS user.** Sessions run as Ivan's Linux user. The `--allowedTools` list is not a
boundary (`uv run`, `make`, `pnpm exec` and git aliases run anything); the Claude Code sandbox,
the `Read` deny rules, the scrubbed environment and the host-side push are defence in depth,
not a hard boundary. A sandbox escape, or a path the deny lists miss, reaches Ivan's `gh`
token (admin on this repository) and his Claude sign-in. Closing this needs a separate Linux
user (or container) without those files; Ivan decides whether that is done before the timer
(DRO-76) is enabled.

**Shared object store.** Sessions write commits into the checkout's `.git`, so they can add
objects and refs there, including `refs/heads/main`. Nothing on the host runs code from refs,
and `fetch` resets `origin/main`; before a manual `git pull`, `checkout` or `reset` in the
checkout, compare `main` with `origin/main`. Host git runs with `GIT_NO_REPLACE_OBJECTS=1`, so `refs/replace/*`
cannot change what the trailer check reads; the pushed content is reviewed anyway.

**One session per worktree.** A worktree serves exactly one session (`create_worktree` refuses
an existing path), and Linear sessions run in the checkout, which sessions cannot write. Keep
both: a later session started in a worktree would load the settings, `.mcp.json` and agent
definitions the earlier one could edit.

**Linear as an outlet.** Linear tools run in the CLI process, outside the sandbox: anything a
session can read (its worktree and home files not on the deny lists) could be posted to Linear.

## When something goes wrong

- **Stop everything:** add the project label `agents-paused` in Linear, or set `AGENTS_PAUSED`
  to `true`. A running session is not interrupted; kill it with `pkill -f "claude -p"`.
- **An issue got `needs-human`:** read the handoff comment and the matching `session_end` line,
  fix the issue or the environment, undo the claim (assignee, claim comment, In Progress → Todo,
  `git worktree remove` and delete the branch), then remove `needs-human`.
- **Exit 2:** a setting is missing or unsafe; the message names it.
- **`halted`:** host git could not create a worktree (`worktree_failed`), so every later claim
  would fail the same way. The conveyor refuses every pass until `make conveyor-trust`. Read
  `<state_dir>/halted`, fix the checkout (and handle the parked issue as for `needs-human`),
  then trust.
- **`untrusted` with a symlink, alternates or unreadable directory in `.git`:** a
  session planted it. Do not run `make conveyor-trust` (it refuses anyway). Look where the link
  points (`ls -l`) and whether anything was written there, delete it, then pause the agents and
  review the last session's worktree before the next pass.
