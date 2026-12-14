"""Everything the conveyor runs on the machine: `gh`, `git` and `claude`, behind an interface."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from conveyor.config import Config


class HostError(RuntimeError):
    """A command failed."""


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


@dataclass(frozen=True)
class SessionResult:
    outcome: str  # success | failure | timeout | max_turns
    detail: str
    session_id: str = ""
    turns: int = 0
    text: str = ""  # the session's final answer


class Host(Protocol):
    def paused_variable(self) -> bool: ...
    def create_worktree(self, branch: str) -> Path: ...
    def run_session(self, session: Session) -> SessionResult: ...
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
    detail = subtype or (stdout.strip()[-200:] if stdout.strip() else "no output")
    return SessionResult("failure", f"exit {returncode}: {detail}", sid, turns, text)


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

    def run_session(self, session: Session) -> SessionResult:
        cfg = self.cfg
        argv = [
            cfg.claude_bin, "-p", session.prompt,
            "--agent", session.agent,
            "--max-turns", str(session.max_turns),
            "--output-format", "json",
            "--permission-mode", cfg.permission_mode,
            "--allowedTools", ",".join(session.tools),
        ]  # fmt: skip
        try:
            # Own process group, so a timeout also stops the tools the session started.
            proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                argv, cwd=session.cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, start_new_session=True,
            )  # fmt: skip
        except OSError as exc:
            return SessionResult("failure", f"could not start {cfg.claude_bin}: {exc}")
        try:
            stdout, _ = proc.communicate(timeout=session.timeout_s)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            return SessionResult("timeout", f"killed after {session.timeout_s} s")
        return parse_session(proc.returncode, stdout)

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
