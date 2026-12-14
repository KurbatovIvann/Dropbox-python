"""A fake host: scripted `claude` answers per stage, recorded calls, no network."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from conveyor.host import Session, SessionResult


def ok(text: str) -> SessionResult:
    return SessionResult("success", "session finished", "sid", 3, text)


CLAIM_JSON = '{"issue": "DRO-12", "branch": "dro-12-add-download"}'


@dataclass
class FakeHost:
    root: Path
    paused: list[bool] = field(default_factory=lambda: [False])
    pick: SessionResult = field(default_factory=lambda: ok("Taking DRO-12.\n" + CLAIM_JSON))
    claim: SessionResult = field(default_factory=lambda: ok("Claimed.\nCLAIMED"))
    implement: SessionResult = field(default_factory=lambda: ok("Committed"))
    report: SessionResult = field(default_factory=lambda: ok("DONE"))
    check: SessionResult = field(default_factory=lambda: ok("STANDS"))
    pr: str | None = "https://github.com/o/r/pull/9"
    worktree_error: Exception | None = None
    push_error: Exception | None = None
    git_dir_error: Exception | None = None
    clean_problems: list[str] = field(default_factory=list)
    fingerprints: list[str] = field(default_factory=lambda: ["same"])
    isolation: list[str] = field(default_factory=list)  # problems prepare_sessions reports
    prepared: int = 0
    sessions: list[Session] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    def paused_variable(self) -> bool:
        # One answer per check; the last one repeats.
        return self.paused.pop(0) if len(self.paused) > 1 else self.paused[0]

    def prepare_sessions(self) -> list[str]:
        self.prepared += 1
        return self.isolation

    def create_worktree(self, branch: str) -> Path:
        self.calls.append(f"worktree {branch}")
        if self.worktree_error:
            raise self.worktree_error
        return self.root / branch

    def clean(self, branches: Sequence[str]) -> tuple[list[str], list[str]]:
        self.calls.append(f"clean {','.join(branches)}")
        return list(branches), self.clean_problems

    def git_fingerprint(self) -> str:
        return self.fingerprints.pop(0) if len(self.fingerprints) > 1 else self.fingerprints[0]

    def check_git_dir(self) -> None:
        if self.git_dir_error:
            raise self.git_dir_error

    def push_branch(self, worktree: Path, branch: str) -> None:
        self.calls.append(f"push {branch}")
        if self.push_error:
            raise self.push_error

    def run_session(self, session: Session) -> SessionResult:
        self.sessions.append(session)
        if "only READS" in session.prompt:
            self.calls.append("pick")
            return self.pick
        if session.prompt.startswith("You run headless, started by the conveyor (DRO-74). Claim"):
            self.calls.append("claim")
            return self.claim
        if "still stands before its work is pushed" in session.prompt:
            self.calls.append("check")
            return self.check
        if "stopped without a pull request" in session.prompt:
            self.calls.append("report")
            return self.report
        self.calls.append("implement")
        return self.implement

    def pull_request_url(self, branch: str) -> str | None:
        self.calls.append(f"pr {branch}")
        return self.pr


def main_checkout(root: Path) -> Path:
    """A checkout on a clean main equal to origin/main, as the timer preflight requires."""
    origin, repo = root / "origin.git", root / "checkout"
    ident = [
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.test",
        "-c",
        "init.defaultBranch=main",
    ]

    def git(*args: str, cwd: Path | None = None) -> None:
        subprocess.run(["git", *ident, *args], check=True, capture_output=True, cwd=cwd)  # noqa: S603, S607

    git("init", "-q", "--bare", str(origin))
    git("clone", "-q", str(origin), str(repo))
    (repo / "README").write_text("x\n")
    git("add", "README", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return repo
