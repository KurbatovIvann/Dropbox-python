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
import signal
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyor.config import Config

TRAILER = "Agent-PR: open"
# Variables that carry a GitHub credential or an SSH agent into a session.
SECRET_ENV = frozenset(
    {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "SSH_AUTH_SOCK"}
)
# Settings no settings file can override: no bypass mode, no auto mode (A2).
LOCKED_SETTINGS = json.dumps(
    {"permissions": {"disableBypassPermissionsMode": "disable", "disableAutoMode": "disable"}}
)


class HostError(RuntimeError):
    """A command failed or a precondition does not hold."""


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


def session_env(base: Mapping[str, str], state_dir: Path, name: str, email: str) -> dict[str, str]:
    """The environment of a `claude` session: no GitHub token, no SSH agent, an empty `gh`
    config (which also drops the `gh auth git-credential` helper) and a git config that only
    names the author. Git may commit but has no credential to push with."""
    env = {k: v for k, v in base.items() if k not in SECRET_ENV}
    gh_dir = state_dir / "gh-empty"
    gh_dir.mkdir(parents=True, exist_ok=True)
    gitconfig = state_dir / "session.gitconfig"
    gitconfig.write_text(f"[user]\n\tname = {name}\n\temail = {email}\n", encoding="utf-8")
    env.update(
        GH_CONFIG_DIR=str(gh_dir),
        GIT_CONFIG_GLOBAL=str(gitconfig),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ASKPASS="/bin/false",
        SSH_ASKPASS="/bin/false",
        # An empty helper value resets any helper the repository's own config names.
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="credential.helper",
        GIT_CONFIG_VALUE_0="",
    )
    return env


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

    def _run(self, *args: str, cwd: Path | None = None) -> str:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            args,
            check=False,
            cwd=cwd or self.cfg.repo_dir,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise HostError(f"{args[0]} {args[1]}: {proc.stderr.strip()[-300:]}")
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
        self._run("git", "fetch", "--quiet", "origin", "main")
        self._run("git", "worktree", "add", "--quiet", "-b", branch, str(path), "origin/main")
        return path

    def git_fingerprint(self) -> str:
        """A hash of every git config and hook file the host push reads. A session can run
        commands (B1), so the push is refused when any of them changed while it ran."""
        common = Path(
            self._run("git", "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        )
        home = Path.home()
        files = [common / "config", home / ".gitconfig", home / ".config" / "git" / "config"]
        hooks = common / "hooks"
        files += sorted(hooks.iterdir()) if hooks.is_dir() else []
        files += sorted(common.glob("worktrees/*/config.worktree"))
        digest = hashlib.sha256()
        for f in files:
            digest.update(str(f).encode() + b"\0")
            digest.update(f.read_bytes() if f.is_file() else b"<absent>")
        return digest.hexdigest()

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
            "--settings", LOCKED_SETTINGS,
            "--allowedTools", ",".join(session.tools),
        ]  # fmt: skip
        try:
            env = session_env(os.environ, cfg.state_dir, *self._author())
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
        return parse_session(proc.returncode, stdout)

    def push_branch(self, worktree: Path, branch: str) -> None:
        """Push the session's commits: only `branch`, only when HEAD is on it and carries the
        relay trailer. Fixed refspec, never main; hooks are skipped (`--no-verify`)."""
        head = self._run("git", "symbolic-ref", "--short", "HEAD", cwd=worktree).strip()
        if head != branch:
            raise HostError("the worktree is not on the claimed branch")
        message = self._run("git", "log", "-1", "--format=%B", cwd=worktree)
        if TRAILER not in (line.strip() for line in message.splitlines()):
            raise HostError(f"the last commit has no '{TRAILER}' trailer")
        ref = f"refs/heads/{branch}"
        self._run("git", "push", "--no-verify", "--quiet", "origin", f"{ref}:{ref}", cwd=worktree)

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
