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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyor.config import Config

TRAILER = "Agent-PR: open"
# Paths a conveyor push may never touch (DRO-90): a workflow on a pushed branch runs with the
# repository's Actions token and secrets and could post required checks for other PRs.
PROTECTED_PUSH_PATHS = (".github",)


def protected_paths(paths: Sequence[str]) -> list[str]:
    """The paths in `paths` at or below a PROTECTED_PUSH_PATHS entry."""
    return sorted(
        {
            p
            for p in paths
            if any(p == root or p.startswith(root + "/") for root in PROTECTED_PUSH_PATHS)
        }
    )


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
WSL_INTEROP = Path("/proc/sys/fs/binfmt_misc/WSLInterop")
# Exit code of coreutils `timeout` when the limit is hit (137 after its follow-up SIGKILL).
TIMEOUT_EXIT = frozenset({124, 137})
BUNDLE_HEADERS = frozenset({b"# v2 git bundle\n", b"# v3 git bundle\n"})
SMOKE_MARK = "conveyor smoke test"
SMOKE_PROMPT = f"""Smoke test of the conveyor sandbox (DRO-87); no Linear, no issue. Run
`make check-fast`. If it passes, run `git commit --allow-empty -m "{SMOKE_MARK}"`. Answer with
the last lines of the make output."""
SMOKE_TOOLS = ("Bash(make:*)", "Bash(git:*)")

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
                "network": {"allowedDomains": list(SANDBOX_DOMAINS)},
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


@dataclass(frozen=True)
class SessionResult:
    outcome: str  # success | failure | timeout | max_turns
    detail: str  # fixed wording or the CLI's result subtype, never session output (A3)
    session_id: str = ""
    turns: int = 0
    text: str = ""  # the session's final answer


class Host(Protocol):
    def paused_variable(self) -> bool: ...
    def prepare_sessions(self) -> list[str]: ...
    def create_worktree(self, branch: str) -> Path: ...
    def git_fingerprint(self) -> str: ...
    def check_git_dir(self) -> None: ...
    def run_session(self, session: Session) -> SessionResult: ...
    def push_branch(self, worktree: Path, branch: str) -> None: ...
    def pull_request_url(self, branch: str) -> str | None: ...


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
        GIT_CONFIG_COUNT="3",
        GIT_CONFIG_KEY_0="credential.helper",
        GIT_CONFIG_VALUE_0="",
        GIT_CONFIG_KEY_1="url.file:///dev/null.pushInsteadOf",
        GIT_CONFIG_VALUE_1="git@github.com:",
        GIT_CONFIG_KEY_2="url.file:///dev/null/.pushInsteadOf",
        GIT_CONFIG_VALUE_2="https://github.com/",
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
        self._agent_run("git", "fetch", "--quiet", "origin", "main", cwd=cfg.agent_clone)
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
                cfg.agent_clone, cfg.session_dir, hidden, toolchain_dirs(cfg.agent_home)
            ),
            "--allowedTools", ",".join(session.tools),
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
            if touched := protected_paths(self._new_paths(sha)):
                raise HostError(
                    "the branch touches paths the conveyor may not push", ", ".join(touched)[:300]
                )
            self._run(
                *git, "push", "--no-verify", "--quiet", self.push_url,
                f"{sha}:refs/heads/{branch}", timeout=300,
            )  # fmt: skip
        finally:
            self.drop_private_ref(branch)

    def _new_paths(self, sha: str) -> list[str]:
        """Every path that any commit of `sha` not yet on the remote main adds, changes,
        deletes or renames (both names). A merge counts the paths it changed against every
        parent (combined diff): a merge from main does not count main's own changes, an evil
        merge does, and the merged side's commits are checked one by one. main is fetched from
        the fixed URL into a private ref, so a stale checkout does not count."""
        git = self._git()
        private = "refs/conveyor/main"
        try:
            self._run(
                *git, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                "--no-auto-maintenance", self.push_url, f"+refs/heads/main:{private}",
                timeout=300,
            )  # fmt: skip
            out = self._run(
                *git, "log", "--format=", "--name-only", "--no-renames", "-c", "--root",
                "-z", sha, "--not", private,
            )  # fmt: skip
            # Belt and braces: the tree the branch ends with, against its merge base with main.
            try:
                self._run(*git, "merge-base", private, sha)
                tree_diff: tuple[str, ...] = (
                    "diff",
                    "--name-only",
                    "--no-renames",
                    "-z",
                    f"{private}...{sha}",
                )
            except HostError:  # unrelated history: every path of the tip counts
                tree_diff = ("ls-tree", "-r", "-t", "--name-only", "-z", sha)
            out += "\0" + self._run(*git, *tree_diff)
        finally:
            with contextlib.suppress(HostError, OSError, subprocess.TimeoutExpired):
                self._run(*git, "update-ref", "-d", private)
        return [p for p in out.split("\0") if p.strip()]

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
