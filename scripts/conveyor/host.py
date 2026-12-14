"""Everything the conveyor runs on the machine: `gh`, `git` and `claude`, behind an interface.

Trust split (security review of PR #44, B1): `claude` sessions run WITHOUT GitHub credentials;
only this module, outside any session, uses the owner's `gh` and git credentials, and only to
read the kill switch, push the claimed branch and look up its PR.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyor.config import Config

TRAILER = "Agent-PR: open"
# Variables that carry a GitHub credential or an SSH agent into a session.
SECRET_ENV = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK"}
)
# Hosts sandboxed Bash may reach: package registries only (Linear and Anthropic are reached by
# the claude process itself, which the Bash sandbox does not wrap).
SANDBOX_DOMAINS = (
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
)
CREDENTIAL_PATHS = (
    "~/.config/gh",
    "~/.ssh",
    "~/.git-credentials",
    "~/.claude",
    "~/.claude.json",
    "~/.aws",
)


TOOLS = ("uv", "node", "pnpm", "corepack")
# packed-refs is rewritten through a lock file at the .git top level, so ref deletes fail in
# sessions; commits, resets and new branches work.
GIT_WRITABLE = ("objects", "refs", "logs", "worktrees")


def session_dir_for(state_dir: Path) -> Path:
    """Sessions' own directory, next to (never inside) the state dir they cannot read."""
    return state_dir.with_name(state_dir.name + "-session")


def session_caches(session_dir: Path) -> dict[str, Path]:
    """Package caches that only sessions use. The host's own caches (`~/.cache/uv`, the pnpm
    store, corepack) hardlink into venvs and `node_modules` that run outside the sandbox, so a
    session must never write them (security review round 4)."""
    return {
        "UV_CACHE_DIR": session_dir / "uv-cache",
        "npm_config_store_dir": session_dir / "pnpm-store",
        "COREPACK_HOME": session_dir / "corepack",
        "XDG_CACHE_HOME": session_dir / "cache",
    }


def toolchain_dirs(home: Path | None = None, hidden: Sequence[Path] = ()) -> list[str]:
    """Home-dir directories of the tools that `make` runs (uv's Pythons, uv, node, pnpm), which
    the read block would hide from sandboxed commands. Resolved when settings are built. Only
    the directory that holds each binary (plus a sibling `lib`), never a shared parent such as
    `~/.local` or `~/.cargo`, whose other files may hold credentials."""
    home = home or Path.home()
    found = {home / ".local" / "share" / "uv" / "python"}
    for tool in TOOLS:
        if not (where := shutil.which(tool)):
            continue
        for path in {Path(where).absolute(), Path(where).resolve()}:
            if not path.is_relative_to(home):
                continue
            found.add(path.parent)
            if path.parent.name == "bin":  # node: .../bin/node and .../lib/node_modules
                found.add(path.parent.parent / "lib")
    shared = {home, home / ".local", home / ".config", home / ".cache", home / ".local" / "lib"}
    # Never re-open a credential path or the conveyor's own dirs, nor anything inside them or
    # above them (e.g. node installed under ~/.claude/local).
    secret = [Path(str(p).replace("~", str(home), 1)) for p in CREDENTIAL_PATHS] + list(hidden)

    def safe(d: Path) -> bool:
        return not any(d.is_relative_to(s) or s.is_relative_to(d) for s in secret)

    return sorted(str(d) for d in found if d.is_dir() and d not in shared and safe(d))


def locked_settings(repo_dir: Path, state_dir: Path, read_dirs: Sequence[str] = ()) -> str:
    """`--settings` for every session; command-line settings outrank user and project files.

    - no bypass or auto mode;
    - no hooks at all: command hooks run outside the sandbox, and the worktree's project hooks
      run `make`, whose Makefile the session can edit;
    - file tools stay inside the working directory, and credential files are denied by name;
    - Bash runs in the Claude Code sandbox, with no unsandboxed fallback, refusing to start
      without it: no reads of credentials, the conveyor state or its code; writes only in the
      worktree and the shared object store; network only to package registries.
    The sandbox is defence in depth, not a hard boundary (runbook, "Known limits")."""
    git_dir = repo_dir / ".git"
    hidden = [
        *CREDENTIAL_PATHS,
        str(state_dir),
        str(repo_dir / "scripts"),
        str(repo_dir / "Makefile"),
    ]
    # In permission rules `/x` is relative to the working directory; `//x` is absolute.
    rules = [p if p.startswith("~") else "/" + p for p in hidden]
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
                    "denyRead": hidden,
                    # The read block hides the home dir; the toolchain must stay readable.
                    "allowRead": list(read_dirs),
                    # Commits write objects and refs to the shared repository, never its config
                    # or hooks (which the host's own git commands would read).
                    # Never a directory the host loads code from (see session_caches).
                    # In .git only what a commit in a linked worktree writes: never .git
                    # itself (config, hooks, commondir, info/...), which steers host git.
                    "allowWrite": [
                        *(str(git_dir / p) for p in GIT_WRITABLE),
                        *(str(d) for d in session_caches(session_dir_for(state_dir)).values()),
                    ],
                    "denyWrite": [str(git_dir / "config"), str(git_dir / "hooks"), str(state_dir)],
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


def session_env(
    base: Mapping[str, str], session_dir: Path, name: str, email: str
) -> dict[str, str]:
    """The environment of a `claude` session: no GitHub token, no SSH agent, an empty `gh`
    config (which also drops the `gh auth git-credential` helper), no global git config, and
    the author in environment variables (no file the sandbox might hide). Git may commit but
    has no credential to push with."""
    env = {k: v for k, v in base.items() if k not in SECRET_ENV}
    gh_dir = session_dir / "gh-empty"
    gh_dir.mkdir(parents=True, exist_ok=True)
    for key, path in session_caches(session_dir).items():
        path.mkdir(parents=True, exist_ok=True)
        env[key] = str(path)
    env.update(
        # Copy, never hardlink, out of the caches.
        UV_LINK_MODE="copy",
        npm_config_package_import_method="copy",
    )
    env.update(
        GH_CONFIG_DIR=str(gh_dir),
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_AUTHOR_NAME=name,
        GIT_AUTHOR_EMAIL=email,
        GIT_COMMITTER_NAME=name,
        GIT_COMMITTER_EMAIL=email,
        GIT_CONFIG_NOSYSTEM="1",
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


def _stop_group(proc: subprocess.Popen[str], grace_s: float = 10) -> None:
    """SIGTERM the session's process group, SIGKILL it after `grace_s`, and never wait forever
    on a pipe that an escaped descendant still holds."""
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)
        try:
            proc.communicate(timeout=wait)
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
        step = " ".join(a for a in args if not a.startswith("-") and "=" not in a)[:40]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                args,
                check=False,
                cwd=cwd or self.cfg.repo_dir,
                # Sessions can write the shared object store; replace refs must not change
                # what the host reads (for example the trailer check).
                # GIT_DIR/GIT_COMMON_DIR pin the repository: a session can write inside .git
                # and must not redirect host git through a planted `commondir` file.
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
        path = self.cfg.worktree_dir / branch
        if path.exists():
            raise HostError(f"worktree {path} already exists")
        self.cfg.worktree_dir.mkdir(parents=True, exist_ok=True)
        self.check_git_dir()
        git = self._git()
        self._run(
            *git, "fetch", "--quiet", "--no-auto-maintenance",
            self.push_url, "+refs/heads/main:refs/remotes/origin/main",
        )  # fmt: skip
        # --no-track: tracking would add a [branch] section to .git/config, which the trust
        # latch covers, so every pass after a claim would refuse to run.
        self._run(
            *git, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(path), "origin/main"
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
        argv = [
            cfg.claude_bin, "-p", session.prompt,
            "--agent", session.agent,
            "--max-turns", str(session.max_turns),
            "--output-format", "json",
            "--permission-mode", session.permission_mode,
            "--settings", locked_settings(
                cfg.repo_dir, cfg.state_dir,
                toolchain_dirs(hidden=(cfg.state_dir, session_dir_for(cfg.state_dir),
                                       cfg.worktree_dir, cfg.repo_dir)),
            ),
            "--allowedTools", ",".join(session.tools),
        ]  # fmt: skip
        try:
            # Its own directory: sessions get nothing from the state dir, which they cannot read.
            session_dir = session_dir_for(cfg.state_dir)
            env = session_env(os.environ, session_dir, *self._author())
            # Own process group, so a timeout also stops the tools the session started.
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                argv, cwd=session.cwd, env=env, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, start_new_session=True,
            )  # fmt: skip
        except OSError as exc:
            return SessionResult("failure", f"could not start the session: {type(exc).__name__}")
        try:
            stdout, _ = proc.communicate(timeout=session.timeout_s)
        except subprocess.TimeoutExpired:
            _stop_group(proc)
            return SessionResult("timeout", f"killed after {session.timeout_s} s")
        # Nothing the session started may outlive it (it could plant files after the checks).
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        return parse_session(proc.returncode, stdout)

    def push_branch(self, worktree: Path, branch: str) -> None:
        """Push the session's commits from `repo_dir`, never from the worktree, whose `.git` file
        the session could point elsewhere. The branch ref lives in the shared repository; its
        tip must carry the relay trailer. Fixed URL and refspec, never main; no hooks, no
        fsmonitor."""
        del worktree  # deliberately unused: see above
        self.check_git_dir()
        git = self._git()
        ref = f"refs/heads/{branch}"
        try:
            sha = self._run(*git, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        except HostError as exc:
            raise HostError("the claimed branch does not exist", exc.detail) from exc
        message = self._run(*git, "log", "-1", "--format=%B", sha)
        if TRAILER not in (line.strip() for line in message.splitlines()):
            raise HostError(f"the last commit has no '{TRAILER}' trailer")
        self._run(
            *git, "push", "--no-verify", "--quiet", self.push_url, f"{sha}:{ref}", timeout=300
        )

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
