"""The pure decisions: the next step for one pull request, and the next issue to start.

Nothing is remembered between runs. Each decision reads only what is true now, so a lost event
or a killed run costs time, never a task.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from merge_policy.policy import Tier

MAX_ATTEMPTS = 2  # runs of one agent step on one commit
MAX_FIX_ROUNDS = 2  # `fix-round-1`, `fix-round-2` (Agent conventions)
MAX_IN_PROGRESS = 2  # issues at once (Agent conventions)
RUN_LIMIT = timedelta(minutes=60)  # an agent silent for longer is treated as dead
CI_START_LIMIT = timedelta(minutes=30)  # GitHub starts CI in seconds, or never


class Action(StrEnum):
    WAIT = "wait"
    START_AUTHOR = "start author"
    START_REVIEW = "start review"
    START_REPAIR = "start repair"
    UPDATE_BRANCH = "update branch"
    MARK_READY = "mark ready"
    ENABLE_AUTO_MERGE = "enable auto-merge"
    ASK_OWNER = "ask the owner to merge"
    CALL_HUMAN = "add needs-human"


class Check(StrEnum):
    GREEN = "green"
    RED = "red"
    RUNNING = "running"


@dataclass(frozen=True)
class Step:
    action: Action
    reason: str


@dataclass(frozen=True)
class Run:
    """The latest agent run the controller started on this commit."""

    action: Action
    attempt: int
    started_at: datetime


@dataclass(frozen=True)
class PullState:
    tier: Tier
    head_at: datetime
    required_checks: frozenset[str]
    checks: dict[str, Check] = field(default_factory=dict)
    failed_reviews: tuple[str, ...] = ()
    missing_reviews: tuple[str, ...] = ()
    draft: bool = True
    auto_merge: bool = False
    paused: bool = False
    needs_human: bool = False
    fix_rounds: int = 0
    mergeable: bool | None = True  # None: GitHub has not computed it yet
    behind: bool = False
    run: Run | None = None


def next_step(pr: PullState, now: datetime) -> Step:
    """The first rule that applies wins, so the order of the rules is the policy."""
    return _held(pr, now) or _commit(pr) or _ci(pr, now) or _review(pr) or _merge(pr)


def _held(pr: PullState, now: datetime) -> Step | None:
    if pr.paused:
        return Step(Action.WAIT, "agents are paused")
    if pr.needs_human:
        return Step(Action.WAIT, "a human was already called")
    if pr.run and now - pr.run.started_at < RUN_LIMIT:
        return Step(Action.WAIT, f"{pr.run.action}, attempt {pr.run.attempt}, is running")
    return None


def _commit(pr: PullState) -> Step | None:
    """A new commit resets CI and reviews, so what makes one comes before both."""
    if pr.mergeable is None:
        return Step(Action.WAIT, "GitHub is still checking for conflicts")
    if not pr.mergeable:
        return _repair(pr, "the branch conflicts with main")
    if pr.behind:
        return Step(Action.UPDATE_BRANCH, "the branch is behind main")
    return None


def _ci(pr: PullState, now: datetime) -> Step | None:
    red = sorted(n for n in pr.required_checks if pr.checks.get(n) is Check.RED)
    if red:
        return _repair(pr, "CI is red: " + ", ".join(red))
    absent = sorted(pr.required_checks - pr.checks.keys())
    if absent and now - pr.head_at > CI_START_LIMIT:
        return Step(Action.CALL_HUMAN, "CI never started: " + ", ".join(absent))
    if absent or Check.RUNNING in (pr.checks[n] for n in pr.required_checks):
        return Step(Action.WAIT, "CI is running")
    return None


def _review(pr: PullState) -> Step | None:
    if pr.failed_reviews:
        return _repair(pr, "review failed: " + ", ".join(pr.failed_reviews))
    if pr.missing_reviews:
        return _start(pr, Action.START_REVIEW, "no verdict yet: " + ", ".join(pr.missing_reviews))
    return None


def _merge(pr: PullState) -> Step:
    if pr.draft:
        return Step(Action.MARK_READY, "CI and reviews are green")
    if pr.tier is Tier.CRITICAL:
        return Step(Action.ASK_OWNER, "critical, everything is green")
    if not pr.auto_merge:
        return Step(Action.ENABLE_AUTO_MERGE, "ready and green, but nothing will merge it")
    return Step(Action.WAIT, "auto-merge takes it from here")


def _repair(pr: PullState, why: str) -> Step:
    if pr.fix_rounds >= MAX_FIX_ROUNDS:
        return Step(Action.CALL_HUMAN, f"{why}, after {pr.fix_rounds} fix rounds")
    return _start(pr, Action.START_REPAIR, why)


def _start(pr: PullState, action: Action, why: str) -> Step:
    """Start an agent, unless it already died on this commit as often as allowed."""
    done = pr.run.attempt if pr.run and pr.run.action is action else 0
    if done >= MAX_ATTEMPTS:
        return Step(Action.CALL_HUMAN, f"{why}, and {done} runs ended without a result")
    return Step(action, f"{why} (attempt {done + 1})")


@dataclass(frozen=True)
class Issue:
    """A Todo issue labelled `agent-ready`."""

    number: int
    priority: int = 0  # Linear: 1 urgent … 4 low, 0 none
    needs_human: bool = False
    open_blockers: tuple[str, ...] = ()

    @property
    def rank(self) -> tuple[int, int]:
        return (self.priority or 5, self.number)


@dataclass(frozen=True)
class Queue:
    ready: tuple[Issue, ...] = ()
    in_progress: int = 0
    paused: bool = False


def next_issue(queue: Queue) -> Step:
    if queue.paused:
        return Step(Action.WAIT, "agents are paused")
    if queue.in_progress >= MAX_IN_PROGRESS:
        return Step(Action.WAIT, f"{queue.in_progress} issues are already in progress")
    free = [i for i in queue.ready if not i.needs_human and not i.open_blockers]
    if not free:
        return Step(Action.WAIT, f"nothing to start, {len(queue.ready)} ready but held back")
    return Step(Action.START_AUTHOR, f"DRO-{min(free, key=lambda i: i.rank).number}")
