"""Everything the conveyor runs on the machine: `gh`, `git`, `sudo` and `claude`, behind an
interface.

Trust split (security review of PR #44, B1; DRO-87): `claude` sessions run as a dedicated
Linux user (`Config.session_user`) that has its own `claude` login and no GitHub or SSH
credential, and cannot write the checkout, the conveyor state or the owner's home. Sessions
work in that user's own clone. Only this module, running as the owner outside any session,
uses the owner's `gh` and git credentials: to read the kill switch, take the session's commit
(as a bundle, never by reading the session user's repository), check it and push it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pwd
import re
import select
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from conveyor.config import Config
from conveyor.pulls import (
    SHA,
    VERDICT_CONTEXTS,
    AgentPull,
    latest_statuses,
    parse_pulls,
    policy_tiers,
)

TRAILER = "Agent-PR: open"
# Authors whose PR reviews and comments the Steward reads (ADR-002: write access only).
WRITE_ACCESS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
FINDINGS_LIMIT = 24_000
MAIN_REF = "refs/conveyor/main"  # main as the Steward reads its critical paths
# Hosts sandboxed Bash may reach: package registries only (Linear and Anthropic are reached by
# the claude process itself, which the Bash sandbox does not wrap).
SANDBOX_DOMAINS = (
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)
# In the session user's home (`~` there): its own Claude token and anything that would be a
# credential if one ever appeared. Sandboxed Bash and the Read tool never see them.
CREDENTIAL_PATHS = (
    "~/.config/gh",
    "~/.ssh",
    "~/.git-credentials",
    "~/.claude",
    "~/.claude.json",
    "~/.aws",
)
# packed-refs is rewritten through a lock file at the .git top level, so ref deletes fail in
# sessions; commits, resets and new branches work.
GIT_WRITABLE = ("objects", "refs", "logs", "worktrees")
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
# Vercel's comment on a PR links the branch preview: [Preview](https://<alias>.vercel.app).
PREVIEW_LINK = re.compile(r"\[Preview\]\((https://[a-z0-9-]{1,100}\.vercel\.app)/?\)")
VERCEL_BOT = "vercel[bot]"
# File modes a review session may not push: symlinks and submodules (git diff --raw).
FORBIDDEN_MODES = frozenset({"120000", "160000"})
MAX_PUSHED_COMMITS = 20
PAGE = 100
MAX_DESCRIPTION = 140  # GitHub's limit for a commit status description
WSL_INTEROP = Path("/proc/sys/fs/binfmt_misc/WSLInterop")
# Exit code of coreutils `timeout` when the limit is hit (137 after its follow-up SIGKILL).
TIMEOUT_EXIT = frozenset({124, 137})
BUNDLE_HEADERS = frozenset({b"# v2 git bundle\n", b"# v3 git bundle\n"})
SMOKE_MARK = "conveyor smoke test"
SMOKE_PROMPT = f"""Smoke test of the conveyor sandbox (DRO-87); no Linear, no issue. Run
`make check-fast`. If it passes, run `git commit --allow-empty -m "{SMOKE_MARK}"`. Answer with
the last lines of the make output."""
SMOKE_TOOLS = ("Bash(make:*)", "Bash(git:*)")
# Appended to every session's system prompt. Sessions run in dontAsk mode with prefix rules
# such as `Bash(make:*)`, so a compound command (`make check-fast 2>&1 | tail`) is denied as a
# whole; a session that tried one stopped without committing (smoke test, 2026-12-23).
BASH_RULE = (
    "Your Bash tool runs only commands that start with an allowed program (see your allowed "
    "tools); everything else is denied without asking. Run each command on its own: no pipes, "
    "no `;`, `&&` or `||`, no `cd`, no `echo`. The tool already returns the full output and the "
    "exit status, so do not pipe into `tail` or `head`."
)
# Linear's PostComment can target pull requests and their comments, which Linear syncs to
# GitHub; save_comment could not. Nothing but this prompt keeps sessions to the issue (#56).
LINEAR_RULE = (
    "Use the Linear PostComment tool only on the Linear issue you were given, never on a pull "
    "request, a pull request comment or any other entity."
)

# Run as the session user: prints one line per problem with its isolation. Fixed script and
# fixed binaries; paths come as arguments. `test` exits 0 when the condition holds.
ISOLATION_PROBE = r"""
owner_home=$1 repo=$2 state=$3; shift 3
test -x "$owner_home" && echo "can enter the owner's home $owner_home"
for p in "$owner_home" "$repo" "$state" "$repo/.git" "$repo/.git/config" "$repo/.git/hooks" \
         "$repo/.git/refs" "$repo/.git/objects" "$repo/scripts" "$repo/scripts/conveyor" \
         "$repo/Makefile"; do
  test -w "$p" && echo "can write $p"
done
for p in "$owner_home/.config/gh" "$owner_home/.ssh" "$owner_home/.claude"; do
  test -r "$p" && echo "can read $p"
done
for p in "$HOME/.config/gh/hosts.yml" "$HOME/.git-credentials" "$HOME/.ssh"; do
  test -e "$p" && echo "has a credential at $p"
done
test -n "$(ls -A "$HOME/.ssh" 2>/dev/null)" && echo "has files in ~/.ssh"
for s in /var/run/docker.sock /run/docker.sock; do test -w "$s" && echo "can use $s"; done
/usr/bin/sudo -n true 2>/dev/null && echo "can use sudo"
for d in "$@"; do test -x "$d" && echo "can enter the Windows drive $d"; done
command -v claude >/dev/null || echo "has no claude on PATH"
test -d "$HOME/conveyor/repo/.git" || echo "has no clone at ~/conveyor/repo"
exit 0
"""


def session_caches(session_dir: Path) -> dict[str, Path]:
    """Package caches that only sessions use, in the session user's home: copied, never
    hardlinked, so nothing a session writes ends up in code the owner runs."""
    return {
        "UV_CACHE_DIR": session_dir / "uv-cache",
        "npm_config_store_dir": session_dir / "pnpm-store",
        "COREPACK_HOME": session_dir / "corepack",
        "XDG_CACHE_HOME": session_dir / "cache",
    }


def agent_path(home: Path) -> str:
    """PATH of the session user: the tools the setup script installed in its home, then the
    system. Never the owner's PATH, whose directories the session user cannot read."""
    return f"{home}/.local/bin:{home}/.local/node/bin:/usr/local/bin:/usr/bin:/bin"


def toolchain_dirs(home: Path) -> list[str]:
    """Where `make check` finds uv, its Pythons, node and pnpm in the session user's home
    (layout of setup-session-user.sh), re-opened for reading inside the sandbox."""
    return [
        str(home / ".local" / "bin"),
        str(home / ".local" / "node"),
        str(home / ".local" / "share" / "uv" / "python"),
        str(home / ".local" / "share" / "uv" / "tools"),
    ]


def locked_settings(
    clone_dir: Path,
    session_dir: Path,
    hidden: Sequence[str] = (),
    read_dirs: Sequence[str] = (),
    extra_domains: Sequence[str] = (),
) -> str:
    """`--settings` for every session; command-line settings outrank user and project files.

    The dedicated user is the boundary (DRO-87); this is defence in depth on top of it:
    - no bypass or auto mode;
    - no hooks at all: command hooks run outside the sandbox, and the worktree's project hooks
      run `make`, whose Makefile the session can edit;
    - file tools stay inside the working directory, and credential files are denied by name;
    - Bash runs in the Claude Code sandbox, with no unsandboxed fallback, refusing to start
      without it: no reads of the session user's own Claude login, the owner's home or the
      Windows drives; writes only in the worktree, the clone's object store and the
      sessions' caches; network only to package registries."""
    git_dir = clone_dir / ".git"
    denied = [*CREDENTIAL_PATHS, *hidden]
    # In permission rules `/x` is relative to the working directory; `//x` is absolute.
    rules = [p if p.startswith("~") else "/" + p for p in denied]
    return json.dumps(
        {
            "disableAllHooks": True,
            "permissions": {
                "disableBypassPermissionsMode": "disable",
                "disableAutoMode": "disable",
                "blockReadsOutsideWorkingDirectories": True,
                "blockWritesOutsideWorkingDirectories": True,
                "deny": [f"Read({p})" for p in rules] + [f"Read({p}/**)" for p in rules],
            },
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                "allowUnsandboxedCommands": False,
                "filesystem": {
                    "denyRead": denied,
                    # The read block hides the home dir; the toolchain must stay readable.
                    "allowRead": list(read_dirs),
                    # Commits write objects and refs to the clone, never its config or hooks:
                    # in .git only what a commit in a linked worktree writes.
                    "allowWrite": [
                        *(str(git_dir / p) for p in GIT_WRITABLE),
                        *(str(d) for d in session_caches(session_dir).values()),
                    ],
                    "denyWrite": [str(git_dir / "config"), str(git_dir / "hooks")],
                },
                # extra_domains: the PR's preview host, for QA's e2e run only (DRO-75).
                "network": {"allowedDomains": [*SANDBOX_DOMAINS, *extra_domains]},
            },
        },
        sort_keys=True,
    )


class HostError(RuntimeError):
    """A command failed or a precondition does not hold. The message is fixed wording that may
    go to Linear; command output a session could control stays in `detail` (local log only)."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class FetchError(HostError):
    """Fetching main failed (network down, GitHub 5xx, WSL woke without network). Nothing in
    the checkout is suspect, so the conveyor retries later instead of halting (DRO-76)."""


@dataclass(frozen=True)
class Session:
    """One headless `claude -p` run of a role. Generic, so later stages (QA, review, Steward,
    release) reuse it with their own agent, prompt and tools."""

    agent: str
    prompt: str
    cwd: Path
    tools: tuple[str, ...]
    max_turns: int
    timeout_s: int
    permission_mode: str = "dontAsk"
    allowed_domains: tuple[str, ...] = ()  # beyond the package registries (QA's preview)


@dataclass(frozen=True)
class SessionResult:
    outcome: str  # success | failure | timeout | max_turns
    detail: str  # fixed wording or the CLI's result subtype, never session output (A3)
    session_id: str = ""
    turns: int = 0
    text: str = ""  # the session's final answer


@dataclass(frozen=True)
class BranchDiff:
    """What a session committed on top of a PR head, read by host git (DRO-77)."""

    sha: str  # the new tip
    changes: tuple[tuple[str, str], ...]  # (status letter, path), renames split in D + A
    patch: str  # `git diff -U0 --no-renames`, prefixes pinned to a/ and b/
    has_merges: bool
    commits: int = 1  # commits between the PR head and the new tip


class Host(Protocol):
    def paused_variable(self) -> bool: ...
    def prepare_sessions(self) -> list[str]: ...
    def create_worktree(self, branch: str) -> Path: ...
    def clean(self, branches: Sequence[str]) -> tuple[list[str], list[str]]: ...
    def git_fingerprint(self) -> str: ...
    def check_git_dir(self) -> None: ...
    def run_session(self, session: Session) -> SessionResult: ...
    def push_branch(self, worktree: Path, branch: str) -> None: ...
    def pull_request_url(self, branch: str) -> str | None: ...
    # Review stage (DRO-75); the Steward stage (DRO-77) reuses them.
    def agent_pulls(self) -> list[AgentPull]: ...
    def pr_worktree(self, branch: str, sha: str, name: str) -> Path: ...
    def remove_worktree(self, path: Path) -> None: ...
    def push_fast_forward(
        self,
        local_branch: str,
        branch: str,
        base_sha: str,
        allowed: Callable[[str], bool],
        expected_tip: str | None = None,
    ) -> str | None: ...
    def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None: ...
    def add_label(self, number: int, label: str) -> None: ...
    def wait_preview(self, pr: AgentPull) -> str | None: ...
    def mark_ready(self, pr: AgentPull) -> None: ...
    def pr_head(self, number: int) -> str: ...
    # Steward stage (DRO-77).
    def check_runs(self, sha: str) -> list[dict[str, Any]]: ...
    def pr_findings(self, number: int, sha: str) -> str: ...
    def branch_diff(self, base_sha: str, local_branch: str) -> BranchDiff: ...
    def main_file(self, path: str) -> str | None: ...


def parse_session(returncode: int, stdout: str) -> SessionResult:
    """Read `claude -p --output-format json`: one result object (subtype, is_error, ...)."""
    try:
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    subtype = str(data.get("subtype", ""))
    sid, turns = str(data.get("session_id", "")), int(data.get("num_turns") or 0)
    text = str(data.get("result") or "")
    if subtype == "error_max_turns":
        return SessionResult("max_turns", f"hit --max-turns after {turns} turns", sid, turns, text)
    if returncode == 0 and subtype == "success" and not data.get("is_error"):
        return SessionResult("success", "session finished", sid, turns, text)
    kind = subtype if re.fullmatch(r"[a-z_]{1,40}", subtype) else "no result"
    return SessionResult("failure", f"exit {returncode}: {kind}", sid, turns, text)


def session_env(home: Path, session_dir: Path, name: str, email: str) -> dict[str, str]:
    """The whole environment of a command run as the session user, built from nothing (`env -i`):
    nothing of the owner's environment reaches it. No GitHub token, no SSH agent, an empty
    `gh` config, no global or system git config, the author in variables, and every push URL
    to GitHub rewritten to nowhere. Git may commit and fetch (public repository) but not push."""
    env = {
        "HOME": str(home),
        "USER": home.name,
        "LOGNAME": home.name,
        "PATH": agent_path(home),
        "LANG": "C.UTF-8",
        "SHELL": "/bin/bash",
    }
    env.update({key: str(path) for key, path in session_caches(session_dir).items()})
    env.update(
        # Copy, never hardlink, out of the caches.
        UV_LINK_MODE="copy",
        npm_config_package_import_method="copy",
        COREPACK_ENABLE_DOWNLOAD_PROMPT="0",
        GH_CONFIG_DIR=str(session_dir / "gh-empty"),
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_SSH_COMMAND="/bin/false",
        GIT_ASKPASS="/bin/false",
        SSH_ASKPASS="/bin/false",
        # An empty helper value resets any helper the repository's own config names, and every
        # push URL to GitHub is rewritten to nowhere; fetch still works (public repository).
        GIT_CONFIG_COUNT="5",
        GIT_CONFIG_KEY_0="credential.helper",
        GIT_CONFIG_VALUE_0="",
        GIT_CONFIG_KEY_1="url.file:///dev/null.pushInsteadOf",
        GIT_CONFIG_VALUE_1="git@github.com:",
        GIT_CONFIG_KEY_2="url.file:///dev/null/.pushInsteadOf",
        GIT_CONFIG_VALUE_2="https://github.com/",
        # No detached auto gc/maintenance after a session's commit: it would outlive the
        # session (it daemonizes) and rewrite the clone while the next step reads it.
        GIT_CONFIG_KEY_3="gc.auto",
        GIT_CONFIG_VALUE_3="0",
        GIT_CONFIG_KEY_4="maintenance.auto",
        GIT_CONFIG_VALUE_4="false",
    )
    return env


def windows_drives(mnt: Path = Path("/mnt")) -> list[str]:
    """WSL's Windows drive mounts (/mnt/c, ...): the session user must not enter them."""
    if not mnt.is_dir():
        return []
    return sorted(str(d) for d in mnt.iterdir() if re.fullmatch(r"[a-z]", d.name))


def wsl_interop_enabled(flag: Path = WSL_INTEROP) -> bool:
    """WSL interop runs any Windows executable as the owner's Windows user, whichever Linux user
    starts it, so it would bypass the session user (DRO-87)."""
    try:
        return flag.read_text().splitlines()[0].strip() == "enabled"
    except (OSError, IndexError):
        return False


def _included(configs: list[Path]) -> list[Path]:
    """Files that `include.path` / `includeIf.*.path` pull into these git configs (one level)."""
    found: list[Path] = []
    for config in configs:
        if not config.is_file():
            continue
        for match in re.finditer(
            r"(?m)^\s*path\s*=\s*(.+?)\s*$", config.read_text(errors="replace")
        ):
            raw = match.group(1).strip('"')
            path = Path(raw).expanduser()
            found.append(path if path.is_absolute() else config.parent / path)
    return found


def git_symlinks(git_dir: Path) -> list[Path]:
    """Paths in the parts of `.git` sessions may write that host git must not touch: symlinks
    (host git would follow one and write a ref or reflog outside the sandbox, security round
    6), FIFOs, sockets and other non-regular files (git blocks on a FIFO, round 8),
    directories that are not rwx for the owner (they could hide a symlink from the scan,
    round 7) and anything the scan could not read. Git creates none of these. Fails closed."""
    found: list[Path] = []

    def unreadable(err: OSError) -> None:
        found.append(Path(err.filename) if err.filename else git_dir)

    for part in GIT_WRITABLE:
        top = git_dir / part
        if top.is_symlink():
            found.append(top)
            continue
        if not top.exists():
            continue
        for root, dirs, files in os.walk(top, onerror=unreadable):
            here = Path(root)
            # A directory without x lists its names but cannot lstat them (PermissionError,
            # QA round 8); a racing prune removes one. Either way: report, never raise.
            try:
                if stat.S_IMODE(here.lstat().st_mode) & stat.S_IRWXU != stat.S_IRWXU:
                    found.append(here)
                    continue
                found += [here / n for n in dirs if (here / n).is_symlink()]
                found += [here / n for n in files if not stat.S_ISREG((here / n).lstat().st_mode)]
            except OSError:
                found.append(here)
    return sorted(set(found))


def _stop_group(proc: subprocess.Popen[str] | subprocess.Popen[bytes], grace_s: float = 10) -> None:
    """SIGTERM the session's process group, SIGKILL it after `grace_s`, and never wait forever
    on a pipe that an escaped descendant still holds."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.communicate(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _stop_without_reading(proc: subprocess.Popen[bytes], grace_s: float = 1) -> None:
    """Like `_stop_group`, but only waits for the exit: never reads the process's output."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


class LocalHost:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        # Fixed URL for fetch and push, whatever `origin` says (it may be an SSH URL, which
        # host git does not allow). Tests point it at a local bare repository.
        self.push_url = f"https://github.com/{cfg.repo}.git"
        # Transports host git may use: no ext::, ssh or file remotes a session could plant.
        self.protocols: tuple[str, ...] = ("https",)
        # Bounds on the session user's bundle export (tests lower them).
        self.export_timeout_s = 300.0
        self.max_bundle_bytes = MAX_BUNDLE_BYTES
        self._main_fetched = False

    def _git(self) -> tuple[str, ...]:
        """Host git: no hooks, no fsmonitor, only the allowed transports."""
        allow = [a for p in self.protocols for a in ("-c", f"protocol.{p}.allow=always")]
        return (
            "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "protocol.allow=never", *allow,
            "-c", "core.alternateRefsCommand=true",
            # No auto gc/maintenance: `fetch` would start a detached `gc --auto` that outlives
            # the timeout and runs `worktree prune`/`prune` while a session plants symlinks
            # (security round 8).
            "-c", "gc.auto=0", "-c", "maintenance.auto=false",
        )  # fmt: skip

    def _run(self, *args: str, cwd: Path | None = None, timeout: int = 120) -> str:
        """Run a command as the owner, in the checkout."""
        step = " ".join(a for a in args if not a.startswith("-") and "=" not in a)[:40]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                args,
                check=False,
                cwd=cwd or self.cfg.repo_dir,
                # GIT_DIR/GIT_COMMON_DIR pin the repository: nothing planted in .git (a
                # `commondir` file) may redirect host git.
                env={
                    **os.environ,
                    "GIT_NO_REPLACE_OBJECTS": "1",
                    "GIT_DIR": str(self.cfg.repo_dir / ".git"),
                    "GIT_COMMON_DIR": str(self.cfg.repo_dir / ".git"),
                },
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(f"{step} timed out") from exc
        if proc.returncode != 0:
            raise HostError(f"{step} failed", proc.stderr.strip()[-300:])
        return proc.stdout

    # ------------------------------------------------------------------ the session user
    def _as_agent(self, argv: Sequence[str], cwd: Path | None = None) -> list[str]:
        """argv that runs `argv` as the session user with only `session_env`: `sudo -n` (the
        setup script's sudoers rule; never a password prompt), then `env -i` so not one
        variable of the owner's environment reaches the command."""
        cfg = self.cfg
        env = session_env(cfg.agent_home, cfg.session_dir, *self._author())
        chdir = ["-C", str(cwd)] if cwd else []
        return [
            cfg.sudo_bin, "-n", "-u", cfg.session_user, "--",
            "/usr/bin/env", "-i", *chdir, *(f"{k}={v}" for k, v in sorted(env.items())), *argv,
        ]  # fmt: skip

    def _agent_run(self, *argv: str, cwd: Path | None = None, timeout: int = 300) -> str:
        step = " ".join(a for a in argv if not a.startswith("-"))[:40]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                self._as_agent(argv, cwd),
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise HostError(f"{step} timed out (as {self.cfg.session_user})") from exc
        if proc.returncode != 0:
            raise HostError(f"{step} failed (as {self.cfg.session_user})", proc.stderr[-300:])
        return proc.stdout

    def _agent_uid(self) -> int | None:
        try:
            return pwd.getpwnam(self.cfg.session_user).pw_uid
        except KeyError:
            return None

    def _kill_leftovers(self) -> None:
        """Stop every process of the session user once a session ends: a session must not
        leave a daemon behind. Only the conveyor runs as that user (one pass at a time)."""
        uid = self._agent_uid()
        if uid is None or uid in {0, os.geteuid()}:
            return
        with contextlib.suppress(HostError, OSError):
            self._agent_run("/usr/bin/pkill", "-KILL", "-U", str(uid), timeout=60)

    def prepare_sessions(self) -> list[str]:
        """Before any session: is the session user really isolated? Then bring its clone up to
        date. Returns problems, each fixed wording; empty means sessions may run."""
        cfg = self.cfg
        uid = self._agent_uid()
        if uid is None:
            return [f"user {cfg.session_user} does not exist: run `make conveyor-session-user`"]
        if uid in {0, os.geteuid()}:
            return [f"user {cfg.session_user} is root or the owner; sessions need their own user"]
        problems = []
        if wsl_interop_enabled() and not cfg.allow_wsl_interop:
            problems.append(
                "WSL interop is on and CONVEYOR_ALLOW_WSL_INTEROP=false: any user can start "
                "Windows programs as the owner (runbook, 'Session user')"
            )
        try:
            out = self._agent_run(
                "/bin/sh", "-c", ISOLATION_PROBE, "probe",
                str(Path.home()), str(cfg.repo_dir), str(cfg.state_dir), *windows_drives(),
                timeout=60,
            )  # fmt: skip
        except (HostError, OSError) as exc:
            return [*problems, f"cannot run commands as {cfg.session_user} ({exc})"]
        problems += [f"{cfg.session_user} {line}" for line in out.splitlines() if line.strip()]
        if problems:
            return problems
        try:
            # allowWrite paths must exist for the sandbox to let a session write them.
            dirs = [str(d) for d in session_caches(cfg.session_dir).values()]
            self._agent_run("/bin/mkdir", "-p", *dirs, str(cfg.session_dir / "gh-empty"))
            self._agent_run("git", "fetch", "--quiet", "origin", "main", cwd=cfg.agent_clone)
            self._agent_run(
                "git", "checkout", "--quiet", "--force", "--detach", "origin/main",
                cwd=cfg.agent_clone,
            )  # fmt: skip
            self._agent_run("git", "worktree", "prune", cwd=cfg.agent_clone)
            # corepack ignores the sandbox's HTTP proxy, so inside a session it cannot download
            # the pinned pnpm (EAI_AGAIN, smoke test 2026-12-23). Fetch it here, outside the
            # sandbox, into the sessions' COREPACK_HOME; sessions then find it cached.
            # The owner cannot read the session user's home, so the user checks for package.json.
            self._agent_run(
                "/bin/sh", "-c", "test ! -f package.json || corepack install",
                cwd=cfg.agent_clone, timeout=300,
            )  # fmt: skip
        except (HostError, OSError) as exc:
            return [f"could not update the clone of {cfg.session_user} ({exc})"]
        return []

    # ------------------------------------------------------------------ owner side
    def paused_variable(self) -> bool:
        """Repo variable AGENTS_PAUSED. Any failure, a missing variable included, means paused."""
        try:
            value = self._run(
                "gh", "api", f"repos/{self.cfg.repo}/actions/variables/AGENTS_PAUSED",
                "--jq", ".value",
            )  # fmt: skip
        except (HostError, OSError, subprocess.TimeoutExpired):
            return True
        return value.strip().lower() != "false"

    def create_worktree(self, branch: str) -> Path:
        """A fresh worktree on `branch` in the session user's clone, made by that user. Fails if
        the branch or the directory already exists."""
        cfg = self.cfg
        path = cfg.worktree_dir / branch
        try:
            self._agent_run("git", "fetch", "--quiet", "origin", "main", cwd=cfg.agent_clone)
        except HostError as exc:
            raise FetchError("could not fetch main", exc.detail) from exc
        self._agent_run(
            "git", "worktree", "add", "--quiet", "--no-track", "-b", branch, str(path),
            "origin/main", cwd=cfg.agent_clone,
        )  # fmt: skip
        return path

    def git_fingerprint(self) -> str:
        """A hash of what the program trusts and a session could change: every git config and
        hook file a host git command reads, and the conveyor's own code. Computed without
        running git. Checked after each session and, saved, at the start of the next pass."""
        common = self.cfg.repo_dir / ".git"
        home = Path.home()
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
        files = [common / "config", home / ".gitconfig", xdg / "git" / "config"]
        # Must stay absent: it would redirect the repository (host git also pins GIT_DIR).
        files.append(common / "commondir")
        # Must stay absent too: alternates make host fetch run git in a session-chosen repo.
        files.append(common / "objects" / "info" / "alternates")
        for folder in (common / "hooks", self.cfg.repo_dir / "scripts" / "conveyor"):
            if folder.is_dir():
                files += sorted(p for p in folder.rglob("*") if "__pycache__" not in p.parts)
        files += sorted(common.glob("worktrees/*/config.worktree"))
        files.append(self.cfg.repo_dir / "Makefile")
        # Modules that `PYTHONPATH=scripts` puts ahead of the standard library (json.py,
        # sitecustomize.py, ...) in the host process.
        scripts = self.cfg.repo_dir / "scripts"
        if scripts.is_dir():
            files += sorted(p for p in scripts.glob("*") if p.is_file())
            files += sorted(scripts.glob("*/__init__.py"))  # packages shadow modules too
        files += _included(files[:3])
        # One line per file, so a tripped latch can name what changed.
        lines = []
        for f in files:
            body = f.read_bytes() if f.is_file() else b"<absent>"
            lines.append(f"{hashlib.sha256(body).hexdigest()}  {f}")
        lines += [f"symlink  {link}" for link in git_symlinks(common)]
        if scripts.is_dir():  # a new package or module next to conveyor changes the import path
            names = ",".join(sorted(p.name for p in scripts.iterdir() if p.name != "__pycache__"))
            lines.append(f"{hashlib.sha256(names.encode()).hexdigest()}  {scripts}/*")
        return "\n".join(lines)

    def check_git_dir(self) -> None:
        """Raise HostError if .git holds what host git must not touch (symlinks, locked
        directories, alternates). Checked before trusting, before a pass picks anything, and
        right before host git writes refs."""
        common = self.cfg.repo_dir / ".git"
        try:
            planted = bool(git_symlinks(common)) or os.path.lexists(
                common / "objects" / "info" / "alternates"
            )
        except OSError:
            planted = True
        if planted:
            raise HostError(
                "the repository's .git holds a symlink, a locked directory or alternates;"
                " not touching it"
            )

    def _author(self) -> tuple[str, str]:
        """The checkout's git author, for the session's commits (the relay keys on the pusher)."""
        try:
            name = self._run("git", "config", "user.name").strip()
            email = self._run("git", "config", "user.email").strip()
        except (HostError, OSError, subprocess.TimeoutExpired):
            return "dbx-conveyor", "conveyor@localhost"
        return name or "dbx-conveyor", email or "conveyor@localhost"

    def run_session(self, session: Session) -> SessionResult:
        cfg = self.cfg
        hidden = [str(Path.home()), str(cfg.repo_dir), str(cfg.state_dir), "/mnt"]
        claude = [
            cfg.claude_bin, "-p", session.prompt,
            "--agent", session.agent,
            "--max-turns", str(session.max_turns),
            "--output-format", "json",
            "--permission-mode", session.permission_mode,
            "--settings", locked_settings(
                cfg.agent_clone, cfg.session_dir, hidden, toolchain_dirs(cfg.agent_home),
                session.allowed_domains,
            ),
            "--allowedTools", ",".join(session.tools),
            "--append-system-prompt", f"{BASH_RULE} {LINEAR_RULE}",
        ]  # fmt: skip
        # `timeout` runs as the session user and stops its whole process group; the owner
        # cannot signal that user's processes, only sudo.
        limit = ["/usr/bin/timeout", "-k", "30", str(session.timeout_s)]
        # Output goes to a file, not a pipe: a process the session left behind must not hold
        # the pass open after `claude` exits.
        with tempfile.TemporaryFile(mode="w+") as out:
            try:
                proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                    self._as_agent([*limit, *claude], cwd=session.cwd),
                    stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                )  # fmt: skip
            except OSError as exc:
                return SessionResult(
                    "failure", f"could not start the session: {type(exc).__name__}"
                )
            try:
                proc.wait(timeout=session.timeout_s + 90)
            except subprocess.TimeoutExpired:
                _stop_group(proc)
                return SessionResult("timeout", f"killed after {session.timeout_s} s")
            finally:
                self._kill_leftovers()
            out.seek(0)
            stdout = out.read()
        if proc.returncode in TIMEOUT_EXIT:
            return SessionResult("timeout", f"killed after {session.timeout_s} s")
        return parse_session(proc.returncode, stdout)

    def _export_bundle(self, branch: str, dest: Path) -> None:
        """`git bundle create` run by the session user, streamed into a file the owner holds.
        The owner never reads the session user's repository or runs git in it. The session
        user controls that writer (its git, its clone, FIFOs in it), so the export is bounded
        three ways: `timeout` as the session user, a deadline checked around every read
        (`select`), and a size cap. A stalled or endless stream is stopped, never waited on."""
        limit = int(self.export_timeout_s)
        argv = self._as_agent(
            ["/usr/bin/timeout", "-k", "5", str(max(1, limit)),
             "git", "bundle", "create", "--quiet", "-", f"refs/heads/{branch}"],
            cwd=self.cfg.agent_clone,
        )  # fmt: skip
        deadline = time.monotonic() + self.export_timeout_s
        written = 0
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip
        assert proc.stdout is not None  # noqa: S101 - stdout=PIPE
        fd = proc.stdout.fileno()
        try:
            with dest.open("wb") as out:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([fd], [], [], left)[0]:
                        raise HostError("exporting the session's branch timed out")
                    chunk = os.read(fd, 1 << 20)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > self.max_bundle_bytes:
                        raise HostError("the session's branch is too large to export")
                    out.write(chunk)
            try:
                code = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise HostError("exporting the session's branch timed out") from exc
            if code in TIMEOUT_EXIT:
                raise HostError("exporting the session's branch timed out")
            if code != 0:
                raise HostError(
                    "could not export the claimed branch: it does not exist or is unreadable"
                )
        except BaseException:
            # Close our end first: a descendant the session user detached (setsid) may keep
            # streaming, and nothing may read it into memory while the export is stopped.
            proc.stdout.close()
            self._kill_leftovers()
            _stop_without_reading(proc)
            raise
        finally:
            proc.stdout.close()
            self._kill_leftovers()
        # Fetch reads a path as a bundle only if it is one; a `gitdir:` file would point git at
        # a repository the session user picks (security review round 1, F2).
        with dest.open("rb") as f:
            header = f.readline(64)
        if header not in BUNDLE_HEADERS:
            raise HostError("the session's export is not a git bundle")

    def fetch_branch(self, branch: str) -> str:
        """Bring `branch` of the session user's clone into `refs/conveyor/<branch>` of the
        checkout, objects checked (fsck), and return its sha. Only that one ref is fetched, so
        extra refs in the bundle are ignored; missing prerequisites fail the fetch. The caller
        removes the private ref (`drop_private_ref`)."""
        self.check_git_dir()
        git = self._git()
        private = f"refs/conveyor/{branch}"
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.cfg.state_dir) as tmp:
            bundle = Path(tmp) / "session.bundle"
            self._export_bundle(branch, bundle)
            try:
                self._run(
                    # The bundle is the program's own file, checked above to be a bundle.
                    *git, "-c", "protocol.file.allow=always",
                    "-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true",
                    "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                    "--no-auto-maintenance", str(bundle),
                    f"+refs/heads/{branch}:{private}", timeout=300,
                )  # fmt: skip
            except HostError as exc:
                raise HostError("the session's branch failed the fetch checks", exc.detail) from exc
        return self._run(*git, "rev-parse", "--verify", f"{private}^{{commit}}").strip()

    def drop_private_ref(self, branch: str) -> None:
        with contextlib.suppress(HostError, OSError, subprocess.TimeoutExpired):
            self._run(*self._git(), "update-ref", "-d", f"refs/conveyor/{branch}")

    def push_branch(self, worktree: Path, branch: str) -> None:
        """Take `branch` from the session user's clone (`fetch_branch`), verify the relay
        trailer on its tip and push that sha to the fixed URL and refspec, never main; no
        hooks, no fsmonitor."""
        del worktree  # deliberately unused: only the branch ref counts
        git = self._git()
        try:
            sha = self.fetch_branch(branch)
            message = self._run(*git, "log", "-1", "--format=%B", sha)
            if TRAILER not in (line.strip() for line in message.splitlines()):
                raise HostError(f"the last commit has no '{TRAILER}' trailer")
            self._run(
                *git, "push", "--no-verify", "--quiet", self.push_url,
                f"{sha}:refs/heads/{branch}", timeout=300,
            )  # fmt: skip
        finally:
            self.drop_private_ref(branch)

    def smoke(self) -> str:
        """One real session as the session user, by hand (runbook, before DRO-76): the probe,
        a throwaway worktree, a sandboxed Implementer session that runs `make check-fast` and
        commits, then the export and fetch checks. Pushes nothing; removes the worktree, its
        branch and the private ref. Returns what went wrong, or "" when everything worked."""
        if problems := self.prepare_sessions():
            return "the session user is not isolated: " + "; ".join(problems)
        branch = f"conveyor-smoke-{int(time.time())}"
        try:
            worktree = self.create_worktree(branch)
            result = self.run_session(
                Session("implementer", SMOKE_PROMPT, worktree, SMOKE_TOOLS, 40, 1800)
            )
            if result.outcome != "success":
                return f"the session ended: {result.outcome} ({result.detail})"
            sha = self.fetch_branch(branch)
            message = self._run(*self._git(), "log", "-1", "--format=%B", sha)
            return "" if SMOKE_MARK in message else "the session did not commit"
        except (HostError, OSError) as exc:
            return f"{exc} {getattr(exc, 'detail', '')}".strip()
        finally:
            self.drop_private_ref(branch)
            with contextlib.suppress(HostError, OSError):
                path = str(self.cfg.worktree_dir / branch)
                clone = self.cfg.agent_clone
                self._agent_run("git", "worktree", "remove", "--force", path, cwd=clone)
                self._agent_run("git", "branch", "-D", branch, cwd=clone)

    def clean(self, branches: Sequence[str]) -> tuple[list[str], list[str]]:
        """As the session user: remove the worktrees and local branches of `branches` (work
        that is already on GitHub), prune stale worktree entries, then prune the sessions'
        own uv cache and pnpm store (copy mode puts a full `.venv` and `node_modules` in every
        worktree, and the caches grow forever otherwise). Returns the branches removed and one
        line per step that failed; the rest still runs."""
        cfg = self.cfg
        clone = cfg.agent_clone
        removed: list[str] = []
        problems: list[str] = []
        for branch in branches:
            path = cfg.worktree_dir / branch
            try:
                if path.exists():
                    self._agent_run("git", "worktree", "remove", "--force", str(path), cwd=clone)
                with contextlib.suppress(HostError):  # already gone: nothing to delete
                    self._agent_run(
                        "git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", cwd=clone
                    )
                    self._agent_run("git", "branch", "-D", "--quiet", branch, cwd=clone)
                removed.append(branch)
            except (HostError, OSError) as exc:
                problems.append(f"could not remove {branch}: {exc}")
        # The sessions' own caches only: session_env points UV_CACHE_DIR and the pnpm store
        # there. pnpm comes from the clone's packageManager pin through corepack.
        steps = (
            ("git", "worktree", "prune"),
            ("uv", "cache", "prune"),
            ("pnpm", "store", "prune"),
        )
        for step in steps:
            try:
                self._agent_run(*step, cwd=clone, timeout=900)
            except (HostError, OSError) as exc:
                problems.append(f"{' '.join(step)}: {exc}")
        return removed, problems

    def pull_request_url(self, branch: str) -> str | None:
        """The PR for `branch`. The agent-pr relay opens it about a minute after the push."""
        owner = self.cfg.repo.split("/", 1)[0]
        deadline = time.monotonic() + self.cfg.pr_wait_s
        while True:
            try:
                url = self._run(
                    "gh", "api", f"repos/{self.cfg.repo}/pulls?state=all&head={owner}:{branch}",
                    "--jq", ".[0].html_url // empty",
                ).strip()  # fmt: skip
            except (HostError, OSError, subprocess.TimeoutExpired):
                url = ""
            if url or time.monotonic() >= deadline:
                return url or None
            time.sleep(20)

    # ------------------------------------------------------------ review stage (DRO-75)

    def _gh_json(self, path: str) -> object:
        try:
            return json.loads(self._run("gh", "api", path))
        except ValueError as exc:
            raise HostError("GitHub answered something that is not JSON") from exc

    def _gh_pages(self, path: str, max_pages: int) -> list[object] | None:
        """All items of a paged list endpoint (`per_page=100`), or None if it has more than
        `max_pages` pages. Pages explicitly: `--paginate` can stop after the first page."""
        items: list[object] = []
        for page in range(1, max_pages + 1):
            batch = self._gh_json(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            if not isinstance(batch, list):
                raise HostError("GitHub answered something that is not a list")
            items += batch
            if len(batch) < PAGE:
                return items
        return None

    def agent_pulls(self) -> list[AgentPull]:
        """Open agent PRs (`dro-*` branches of this repository into main) with the latest
        commit status per context on each HEAD and the changed paths. Read with the owner's
        `gh`. Statuses are paged in full: re-posted verdicts pile up on one HEAD."""
        repo = self.cfg.repo
        items = self._gh_pages(f"repos/{repo}/pulls?state=open&base=main", 5) or []
        pulls = []
        for pr in parse_pulls(items, repo):  # type: ignore[arg-type]
            statuses = self._gh_pages(f"repos/{repo}/commits/{pr.sha}/statuses", 20)
            if statuses is None:
                raise HostError("too many statuses on a pull request head")
            # GitHub lists at most 3000 files; more (or none listed) leaves them unknown.
            files = self._gh_pages(f"repos/{repo}/pulls/{pr.number}/files", 29)
            # A rename counts under both names (a move out of a critical path, review of #47).
            paths = None if files is None else tuple(
                str(f.get(key, ""))
                for f in files
                if isinstance(f, dict)
                for key in ("filename", "previous_filename")
                if f.get(key)
            )  # fmt: skip
            found = latest_statuses(statuses)  # type: ignore[arg-type]
            tiers = policy_tiers(statuses)  # type: ignore[arg-type]
            pulls.append(replace(pr, statuses=found, files=paths, policy_tiers=tiers))
        return pulls

    def _review_root(self) -> Path:
        return self.cfg.worktree_dir / "review"

    def pr_worktree(self, branch: str, sha: str, name: str) -> Path:
        """A fresh worktree at the PR's HEAD `sha` on the local branch `conveyor/<name>/<branch>`
        (reset if it exists) in the session user's clone, made by that user (DRO-87), so each
        role starts clean. Also refreshes `origin/main` for the session's diff. The worktree is
        added at the sha itself, never at a ref the session user could move, so the content is
        that commit's (replace objects are off in session_env)."""
        if not SHA.fullmatch(sha) or not re.fullmatch(r"[a-z]+", name):
            raise HostError("bad sha or worktree name")
        cfg = self.cfg
        path = self._review_root() / f"{name}-{branch}"
        self.remove_worktree(path)
        self._agent_run(
            "git", "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch", "--quiet",
            "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main",
            f"+refs/heads/{branch}:refs/conveyor/pr/{branch}", cwd=cfg.agent_clone,
        )  # fmt: skip
        self._agent_run(
            "git", "worktree", "add", "--quiet", "--no-track", "-B", f"conveyor/{name}/{branch}",
            str(path), f"{sha}^{{commit}}", cwd=cfg.agent_clone,
        )  # fmt: skip
        return path

    def remove_worktree(self, path: Path) -> None:
        """Delete a review worktree as the session user (it owns it; rm never follows links)
        and prune git's record of it in that user's clone."""
        if path.parent != self._review_root() or not re.fullmatch(
            r"[a-z]+-dro-[a-z0-9-]+", path.name
        ):
            raise HostError("refusing to remove a worktree outside the review directory")
        clone = self.cfg.agent_clone
        self._agent_run("/bin/rm", "-rf", "--", str(path))
        self._agent_run("git", "worktree", "prune", cwd=clone)

    def push_fast_forward(
        self,
        local_branch: str,
        branch: str,
        base_sha: str,
        allowed: Callable[[str], bool],
        expected_tip: str | None = None,
    ) -> str | None:
        """Push the commits a session added on `local_branch` (in the session user's clone) on
        top of `base_sha` (the PR's HEAD) to `branch`. None if it added none. The branch comes
        over as a bundle into a private ref of the checkout (`fetch_branch`, objects checked);
        every check runs there, as the owner, never in the session user's repository. Refuses
        (HostError) unless `base_sha` is an ancestor of the new tip, at most MAX_PUSHED_COMMITS
        were added, none is a merge, and every commit on its own touches only paths `allowed`
        accepts and adds no symlink or submodule. Pushed by sha without force, so GitHub
        rejects it if the branch moved meanwhile."""
        if not SHA.fullmatch(base_sha):
            raise HostError("bad base sha")
        git = self._git()
        try:
            tip = self.fetch_branch(local_branch)
            if expected_tip is not None and tip != expected_tip:  # the Steward checked this sha
                raise HostError("the session's branch moved after its commits were checked")
            if tip == base_sha:
                return None
            try:
                self._run(*git, "merge-base", "--is-ancestor", base_sha, tip)
            except HostError as exc:
                raise HostError("the session's commits do not build on the PR's head") from exc
            commits = self._run(*git, "rev-list", "--parents", f"{base_sha}..{tip}").split("\n")
            parents = [c.split() for c in commits if c.strip()]
            if len(parents) > MAX_PUSHED_COMMITS:
                raise HostError(f"the session added more than {MAX_PUSHED_COMMITS} commits")
            if any(len(c) != len(("sha", "parent")) for c in parents):  # no merge commits
                raise HostError("the session added a merge commit")
            # Every commit on its own, so a change undone by a later commit is refused too.
            for sha, parent in parents:
                raw = self._run(*git, "diff-tree", "-r", "--raw", "--no-renames", "-z", parent, sha)
                self._check_paths(raw, allowed)
            self._run(
                *git, "push", "--no-verify", "--quiet", self.push_url,
                f"{tip}:refs/heads/{branch}", timeout=300,
            )  # fmt: skip
            return tip
        finally:
            self.drop_private_ref(local_branch)

    @staticmethod
    def _check_paths(raw: str, allowed: Callable[[str], bool]) -> None:
        """`git diff-tree -r --raw -z` output: refuse symlinks, submodules and paths that
        `allowed` rejects."""
        fields = raw.split("\0")
        for meta, path in zip(fields[0::2], fields[1::2], strict=False):
            if not meta:
                continue
            modes = meta.lstrip(":").split()[:2]
            if FORBIDDEN_MODES.intersection(modes):
                raise HostError(f"the session added a symlink or submodule: {path[:120]}")
            if not allowed(path):
                raise HostError(f"the session changed a path it may not change: {path[:120]}")

    def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None:
        """Ask the agent-status relay to post a verdict as the bot (merge-policy reads it)."""
        if not SHA.fullmatch(sha) or context not in VERDICT_CONTEXTS:
            raise HostError("bad sha or status context")
        if state not in {"success", "failure"} or len(description) > MAX_DESCRIPTION:
            raise HostError("bad status state or description")
        self._run(
            "gh", "api", "-X", "POST", f"repos/{self.cfg.repo}/dispatches",
            "-f", "event_type=agent-status", "-f", f"client_payload[sha]={sha}",
            "-f", f"client_payload[context]={context}", "-f", f"client_payload[state]={state}",
            "-f", f"client_payload[description]={description}",
        )  # fmt: skip

    def add_label(self, number: int, label: str) -> None:
        self._run(
            "gh", "api", "-X", "POST", f"repos/{self.cfg.repo}/issues/{number}/labels",
            "-f", f"labels[]={label}",
        )  # fmt: skip

    def _preview_ready(self, sha: str) -> bool:
        statuses = self._gh_pages(f"repos/{self.cfg.repo}/commits/{sha}/statuses", 20) or []
        vercel = latest_statuses(statuses).get("Vercel")  # type: ignore[arg-type]
        return bool(vercel and vercel.creator == VERCEL_BOT and vercel.state == "success")

    def _preview_link(self, number: int) -> str | None:
        comments = self._gh_json(f"repos/{self.cfg.repo}/issues/{number}/comments?per_page=100")
        for comment in reversed(comments if isinstance(comments, list) else []):
            if (comment.get("user") or {}).get("login") != VERCEL_BOT:
                continue
            if m := PREVIEW_LINK.search(str(comment.get("body") or "")):
                return m.group(1)
        return None

    def wait_preview(self, pr: AgentPull) -> str | None:
        """The preview URL once Vercel reports a successful deployment of the PR's HEAD, or
        None after `preview_wait_s`. The link is the branch alias from Vercel's PR comment."""
        deadline = time.monotonic() + self.cfg.preview_wait_s
        while True:
            try:
                if self._preview_ready(pr.sha) and (url := self._preview_link(pr.number)):
                    return url
            except (HostError, OSError, subprocess.TimeoutExpired):
                pass
            if time.monotonic() >= deadline:
                return None
            time.sleep(30)

    def pr_head(self, number: int) -> str:
        """The PR's HEAD sha right now (it may have moved since `agent_pulls`)."""
        sha = self._run("gh", "api", f"repos/{self.cfg.repo}/pulls/{number}", "--jq", ".head.sha")
        if not SHA.fullmatch(sha.strip()):
            raise HostError("GitHub gave no head sha for the pull request")
        return sha.strip()

    def mark_ready(self, pr: AgentPull) -> None:
        """Draft → ready for review (GraphQL; the local `gh` allows it)."""
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,100}", pr.node_id):
            raise HostError("bad pull request node id")
        self._run(
            "gh", "api", "graphql", "-f", f"id={pr.node_id}", "-f",
            "query=mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
            " { pullRequest { isDraft } } }",
        )  # fmt: skip

    # ------------------------------------------------------------------ Steward (DRO-77)
    def _gh_list(self, path: str, key: str = "") -> list[dict[str, Any]]:
        """`gh api` GET of `repos/<repo>/<path>` whose answer (or its `key`) must be a JSON
        list of objects; anything else reads as empty."""
        data = self._gh_json(f"repos/{self.cfg.repo}/{path}")
        if key and isinstance(data, dict):
            data = data.get(key)
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Check runs on one commit (first 100; the CI here has about a dozen)."""
        return self._gh_list(f"commits/{sha}/check-runs?per_page=100", "check_runs")

    def pr_findings(self, number: int, sha: str, limit: int = FINDINGS_LIMIT) -> str:
        """What the Steward must fix, read with the owner's `gh`: the red verdicts' and red
        checks' descriptions, check-run annotations, and the reviews and comments of people
        with write access (ADR-002). Capped; for the session prompt only."""
        parts: list[str] = []
        for s in self._gh_list(f"commits/{sha}/status", "statuses"):
            if s.get("state") in {"failure", "error"}:
                parts.append(f"status {s.get('context')}: {s.get('description')}")
        for run in self.check_runs(sha):
            if run.get("conclusion") not in {"failure", "timed_out"}:
                continue
            parts.append(f"check {run.get('name')}: {run.get('conclusion')}")
            for a in self._gh_list(f"check-runs/{int(run.get('id') or 0)}/annotations")[:20]:
                parts.append(f"  {a.get('path')}:{a.get('start_line')}: {a.get('message')}")
        for kind, path in (
            ("review", f"pulls/{number}/reviews"),
            ("review comment", f"pulls/{number}/comments"),
            ("comment", f"issues/{number}/comments"),
        ):
            for item in self._gh_list(f"{path}?per_page=100"):
                if item.get("author_association") not in WRITE_ACCESS or not item.get("body"):
                    continue
                where = f" on {item.get('path')}:{item.get('line')}" if item.get("path") else ""
                parts.append(f"{kind}{where} ({item.get('state', '')}):\n{item['body']}")
        text = "\n\n".join(parts) or "(no findings were found)"
        return text if len(text) <= limit else text[-limit:]  # the newest findings come last

    def main_file(self, path: str) -> str | None:
        """A file of main, fetched by the owner from the fixed URL into a private ref (the
        owner's `origin/main` is no longer refreshed since DRO-87), or None if it cannot be
        read. Never the working tree or a PR: the Steward's critical paths come from main."""
        git = self._git()
        try:
            if not self._main_fetched:  # once per host: a pass reads a few files
                self.check_git_dir()
                self._run(
                    *git, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                    "--no-auto-maintenance", self.push_url, f"+refs/heads/main:{MAIN_REF}",
                )  # fmt: skip
                self._main_fetched = True
            return self._run(*git, "show", f"{MAIN_REF}:{path}")
        except HostError:
            return None

    def branch_diff(self, base_sha: str, local_branch: str) -> BranchDiff:
        """What the session committed on `local_branch` (in the session user's clone) since
        `base_sha` (the PR head it started from). The branch comes over as a checked bundle
        (`fetch_branch`) and is read with host git in the owner's checkout, never in the session
        user's repository; push_fast_forward fetches it again and pushes only this sha."""
        if not SHA.fullmatch(base_sha):
            raise HostError("bad base sha")
        try:
            return self._branch_diff(base_sha, self.fetch_branch(local_branch))
        finally:
            self.drop_private_ref(local_branch)

    def _branch_diff(self, base_sha: str, sha: str) -> BranchDiff:
        git = self._git()
        try:
            self._run(*git, "merge-base", "--is-ancestor", base_sha, sha)
        except HostError as exc:
            raise HostError(
                "the Steward's commits do not build on the PR head", exc.detail
            ) from exc
        merges = self._run(*git, "rev-list", "--min-parents=2", f"{base_sha}..{sha}").strip()
        commits = int(self._run(*git, "rev-list", "--count", f"{base_sha}..{sha}").strip() or 0)
        names = self._run(*git, "diff", "--name-status", "--no-renames", "-z", base_sha, sha)
        fields = names.split("\0")
        changes = tuple(
            (fields[i][:1], fields[i + 1]) for i in range(0, len(fields) - 1, 2) if fields[i]
        )
        # Pinned output: no repository or user setting may change prefixes, quoting or drivers.
        patch = self._run(
            *git, "-c", "core.quotePath=false", "-c", "diff.noprefix=false",
            "-c", "diff.mnemonicPrefix=false", "diff", "--no-renames", "--no-color",
            "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
            "-U0", base_sha, sha,
        )  # fmt: skip
        return BranchDiff(sha, changes, patch, bool(merges), commits)
