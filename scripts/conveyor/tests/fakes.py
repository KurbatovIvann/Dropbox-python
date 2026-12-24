"""A fake host: scripted `claude` answers per stage, recorded calls, no network."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from conveyor.errors import HostError
from conveyor.host import BranchDiff
from conveyor.pulls import AgentPull, Verdict
from conveyor.sessions import Session, SessionResult


def ok(text: str) -> SessionResult:
    return SessionResult("success", "session finished", "sid", 3, text)


CLAIM_JSON = '{"issue": "DRO-12", "branch": "dro-12-add-download"}'
SHA = "a" * 40
NEW_SHA = "b" * 40
BOT = "dropbox-python-agent[bot]"
# The repository's own critical-path files, as origin/main would serve them to the Steward.
_ROOT = Path(__file__).resolve().parents[3]
REPO_CODEOWNERS = (_ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
REPO_TIERS = (_ROOT / "policy" / "tiers.yml").read_text(encoding="utf-8")


def verdict(text: str = "success") -> SessionResult:
    return ok(f'Done.\n{{"verdict": "{text}", "summary": "{text} on all criteria"}}')


def pull(  # noqa: PLR0913 - a test builder
    *,
    number: int = 7,
    sha: str = SHA,
    draft: bool = True,
    labels: frozenset[str] = frozenset(),
    tier: str | None = "high",
    states: dict[str, str] | None = None,
    **more: str,
) -> AgentPull:
    """An agent PR whose HEAD has bot statuses `states` (qa=..., ai_review=..., security_review=...)
    and merge-policy's tier."""
    every = {**(states or {}), **more}
    statuses = {k.replace("_", "-"): Verdict(v, BOT) for k, v in every.items()}
    if tier:
        statuses["merge-policy"] = Verdict(
            "pending", "dropbox-python-agent[bot]", f"Tier {tier} (path x): waiting"
        )
    files = ("backend/dbx/api/files.py",)
    return AgentPull(
        number, "PR_node", "dro-80-download", "DRO-80", sha, draft, labels, statuses, files
    )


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
    # Review stage (DRO-75)
    pulls: list[AgentPull] = field(default_factory=list)
    pulls_error: Exception | None = None
    roles: dict[str, SessionResult] = field(default_factory=dict)
    pushed_sha: str | None = None
    ff_error: Exception | None = None
    preview: str | None = "https://dropbox-python-git-dro-80-x.vercel.app"
    dispatched: list[tuple[str, str, str, str]] = field(default_factory=list)
    allowed_paths: list[Callable[[str], bool]] = field(default_factory=list)
    ready_check: SessionResult = field(default_factory=lambda: ok("READY"))
    heads: dict[int, str] = field(default_factory=dict)  # HEAD that moved after the listing
    # Steward stage (DRO-77)
    runs: list[dict[str, Any]] = field(default_factory=list)
    steward: SessionResult = field(default_factory=lambda: ok("Fixed.\nFIXED fix-round-1"))
    branch: BranchDiff = field(
        default_factory=lambda: BranchDiff(NEW_SHA, (("M", "backend/dbx/x.py"),), "", False)
    )
    pr_worktree_error: Exception | None = None
    expected_tips: list[str | None] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)
    # Answers of agent_pulls() after the first (the Steward re-reads the PR before its push).
    later_pulls: list[list[AgentPull]] = field(default_factory=list)
    # Files of origin/main (the Steward's critical paths); None = unreadable.
    main_files: dict[str, str | None] = field(
        default_factory=lambda: {
            ".github/CODEOWNERS": REPO_CODEOWNERS,
            "policy/tiers.yml": REPO_TIERS,
        }
    )
    _listed: bool = False

    @property
    def github(self) -> FakeHost:
        """One fake plays both parts, so `calls` keeps the order of git and GitHub steps."""
        return self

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

    def run_session(self, session: Session) -> SessionResult:  # noqa: PLR0911 - one per stage
        self.sessions.append(session)
        if "about to mark it ready" in session.prompt:
            self.calls.append("ready_check")
            return self.ready_check
        if "headless for the conveyor (DRO-77)" in session.prompt:
            used_up = "automatic fixes for it are used" in session.prompt
            name = "limit" if used_up else "steward-report"
            self.calls.append(name)
            return self.report
        if "as the Steward, started by the conveyor (DRO-77)" in session.prompt:
            self.calls.append("steward")
            return self.steward
        if "started by the conveyor (DRO-75)" in session.prompt:
            self.calls.append(f"role {session.agent}")
            return self.roles.get(session.agent, verdict())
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

    def agent_pulls(self) -> list[AgentPull]:
        if self.pulls_error:
            raise self.pulls_error
        if self.later_pulls and self._listed:
            self.pulls = self.later_pulls.pop(0)
        self._listed = True
        return list(self.pulls)

    def pr_worktree(self, branch: str, sha: str, name: str) -> Path:
        self.calls.append(f"pr_worktree {name} {sha[:1]}")
        if self.pr_worktree_error:
            raise self.pr_worktree_error
        return self.root / "review" / f"{name}-{branch}"

    def remove_worktree(self, path: Path) -> None:
        self.calls.append(f"remove {path.name}")

    def push_fast_forward(
        self,
        local_branch: str,
        branch: str,
        base_sha: str,
        allowed: Callable[[str], bool],
        expected_tip: str | None = None,
    ) -> str | None:
        self.expected_tips.append(expected_tip)
        self.calls.append(f"ff {local_branch} -> {branch} on {base_sha[:1]}")
        self.allowed_paths.append(allowed)
        if self.ff_error:
            raise self.ff_error
        return self.pushed_sha

    def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None:
        self.calls.append(f"status {context}={state} on {sha[:1]}")
        self.dispatched.append((sha, context, state, description))

    def add_label(self, number: int, label: str) -> None:
        self.calls.append(f"label #{number} {label}")

    def wait_preview(self, pr: AgentPull) -> str | None:
        self.calls.append("wait_preview")
        return self.preview

    def mark_ready(self, pr: AgentPull) -> None:
        self.calls.append(f"ready #{pr.number}")

    def pr_head(self, number: int) -> str:
        return self.heads.get(number) or next(p.sha for p in self.pulls if p.number == number)

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        self.checked.append(sha)
        return self.runs

    def pr_findings(self, number: int, sha: str) -> str:
        return "ai-review: Important: off-by-one in size()"

    def branch_diff(self, base_sha: str, local_branch: str) -> BranchDiff:
        self.calls.append(f"diff {local_branch} on {base_sha[:1]}")
        return self.branch

    def main_file(self, path: str) -> str | None:
        return self.main_files.get(path)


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


__all__ = ["HostError"]
