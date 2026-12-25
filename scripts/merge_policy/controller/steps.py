"""The pure decisions: the next step for one pull request, and the next issue to start.

Nothing is remembered between runs. Each decision reads only what is true now, so a lost event
or a killed run costs time, never a task.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum

from merge_policy.policy import Tier

MAX_ATTEMPTS = 2  # runs of one agent step on one commit
MAX_FIX_ROUNDS = 2  # `fix-round-1`, `fix-round-2` (Agent conventions)
MAX_IN_PROGRESS = 1  # issues at once (Agent conventions)
RUN_LIMIT = timedelta(minutes=60)  # an agent silent for longer is treated as dead
CI_START_LIMIT = timedelta(minutes=30)  # GitHub starts CI in seconds, or never
REFUSED_PAUSE = timedelta(minutes=30)  # before asking again for a session that was refused
# How long a pull request may wait for somebody else. Longer than the 5-hour window of the
# subscription limit, so an agent that ran out of it can still come back.
PATIENCE = timedelta(hours=6)


class Action(StrEnum):
    WAIT = "wait"
    OPEN_PULL = "open a pull request"
    START_AUTHOR = "start author"
    START_REVIEW = "start review"
    START_REPAIR = "start repair"
    UPDATE_BRANCH = "update branch"
    MARK_READY = "mark ready"
    ENABLE_AUTO_MERGE = "enable auto-merge"
    MERGING = "auto-merge is on"
    ASK_OWNER = "ask the owner to merge"
    LEFT_OVER = "ask to close it"
    CALL_HUMAN = "add needs-human"


# Steps that end only when somebody else does something.
FOR_OTHERS = {
    Action.START_AUTHOR,
    Action.START_REVIEW,
    Action.START_REPAIR,
    Action.MERGING,
    Action.ASK_OWNER,
    Action.LEFT_OVER,
}


class Check(StrEnum):
    GREEN = "green"
    RED = "red"
    RUNNING = "running"


@dataclass(frozen=True)
class Step:
    action: Action
    reason: str
    attempt: int = 0  # for a step that starts an agent
    fix_round: int = 0  # set when this start opens a new round


@dataclass(frozen=True)
class Run:
    """The latest agent run the controller started on this commit."""

    action: Action
    attempt: int
    started_at: datetime
    ended: bool = False
    # Since when no session could be started; `attempt` is then the last one that was.
    refused_since: datetime | None = None


@dataclass(frozen=True)
class PullState:
    tier: Tier
    updated_at: datetime
    quiet_since: datetime  # the last event, not counting the controller's own branch updates
    required_checks: frozenset[str]
    checks: dict[str, Check] = field(default_factory=dict)
    failed_reviews: tuple[str, ...] = ()
    missing_reviews: tuple[str, ...] = ()
    draft: bool = True
    auto_merge: bool = False
    paused: bool = False
    needs_human: bool = False
    issue_closed: bool = False
    fix_rounds: int = 0
    mergeable: bool | None = True  # None: GitHub has not computed it yet
    behind: bool = False
    run: Run | None = None
    sha: str = ""
    ours: bool = False  # the controller opened it, so it may start agents on it
    empty: bool = False  # no changes yet


def next_step(pr: PullState, now: datetime) -> Step:
    """The first rule that applies wins, so the order of the rules is the policy."""
    step = _held(pr, now) or _author(pr) or _commit(pr) or _ci(pr, now) or _review(pr) or _merge(pr)
    # An agent the controller starts itself waits for nobody, unless its start keeps being refused.
    if pr.ours and step.attempt:
        refused_since = pr.run.refused_since if pr.run else None
        too_long = refused_since is not None and now - refused_since > PATIENCE
    else:
        too_long = step.action in FOR_OTHERS and out_of_patience(pr, now)
    if too_long:
        hours = PATIENCE // timedelta(hours=1)
        return Step(Action.CALL_HUMAN, f"{step.reason}, and nothing happened for {hours} hours")
    return step


def out_of_patience(pr: PullState, now: datetime) -> bool:
    return now - pr.quiet_since > PATIENCE


def _held(pr: PullState, now: datetime) -> Step | None:
    if pr.paused:
        return Step(Action.WAIT, "agents are paused")
    if pr.needs_human:
        return Step(Action.WAIT, "a human was already called")
    if pr.run and pr.run.refused_since and now - pr.run.started_at < REFUSED_PAUSE:
        return Step(Action.WAIT, f"{pr.run.action} was refused, probably the usage limit")
    if pr.run and _is_running(pr, pr.run, now):
        return Step(Action.WAIT, f"{pr.run.action}, attempt {pr.run.attempt}, is running")
    if pr.issue_closed:
        return Step(Action.LEFT_OVER, "its issue is already closed")
    return None


def _is_running(pr: PullState, run: Run, now: datetime) -> bool:
    """Nobody reports the end of a run: its result does. An author or a repair ends with a new
    commit, which has no run, and a review with the last missing verdict."""
    if run.ended or now - run.started_at >= RUN_LIMIT:
        return False
    # A failed review is also in `missing_reviews`: it is not a success.
    no_verdict = set(pr.missing_reviews) - set(pr.failed_reviews)
    return run.action is not Action.START_REVIEW or bool(no_verdict)


def _author(pr: PullState) -> Step | None:
    if pr.ours and pr.empty:
        return _start(pr, Action.START_AUTHOR, "the issue has no code yet")
    return None


def _commit(pr: PullState) -> Step | None:
    """A new commit resets CI and reviews, so what makes one comes before both.

    A failed review is the exception: a repair needs it, and makes a new commit anyway.
    """
    if pr.mergeable is None:
        return Step(Action.WAIT, "GitHub is still checking for conflicts")
    if not pr.mergeable:
        return _repair(pr, "the branch conflicts with main")
    if pr.behind and not pr.failed_reviews:
        return Step(Action.UPDATE_BRANCH, "the branch is behind main")
    return None


def _ci(pr: PullState, now: datetime) -> Step | None:
    red = sorted(n for n in pr.required_checks if pr.checks.get(n) is Check.RED)
    if red:
        return _repair(pr, "CI is red: " + ", ".join(red))
    absent = sorted(pr.required_checks - pr.checks.keys())
    if absent and now - pr.updated_at > CI_START_LIMIT:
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
    return Step(Action.MERGING, "everything is green")


def _repair(pr: PullState, why: str) -> Step:
    if pr.run and pr.run.action is Action.START_REPAIR:  # this round is already counted
        return _start(pr, Action.START_REPAIR, why)
    if pr.fix_rounds >= MAX_FIX_ROUNDS:
        return Step(Action.CALL_HUMAN, f"{why}, after {pr.fix_rounds} fix rounds")
    return replace(_start(pr, Action.START_REPAIR, why), fix_round=pr.fix_rounds + 1)


def _start(pr: PullState, action: Action, why: str) -> Step:
    """Start an agent, unless it already died on this commit as often as allowed."""
    done = pr.run.attempt if pr.run and pr.run.action is action else 0
    if done >= MAX_ATTEMPTS:
        return Step(Action.CALL_HUMAN, f"{why}, and {done} runs ended without a result")
    return Step(action, f"{why} (attempt {done + 1})", attempt=done + 1)


@dataclass(frozen=True)
class Issue:
    """A Todo issue labelled for the controller."""

    number: int
    priority: int = 0  # Linear: 1 urgent … 4 low, 0 none
    needs_human: bool = False
    open_blockers: tuple[str, ...] = ()
    tried: bool = False  # it already has a pull request, open or closed
    title: str = ""

    @property
    def rank(self) -> tuple[int, int]:
        return (self.priority or 5, self.number)


@dataclass(frozen=True)
class Queue:
    ready: tuple[Issue, ...] = ()
    in_progress: int = 0  # the controller's open pull requests that wait for no human
    paused: bool = False


def first_free(queue: Queue) -> Issue | None:
    free = [i for i in queue.ready if not (i.needs_human or i.open_blockers or i.tried)]
    return min(free, key=lambda i: i.rank, default=None)


def next_issue(queue: Queue) -> Step:
    if queue.paused:
        return Step(Action.WAIT, "agents are paused")
    if queue.in_progress >= MAX_IN_PROGRESS:
        return Step(Action.WAIT, f"{queue.in_progress} pull request(s) already in progress")
    if not queue.ready:
        return Step(Action.WAIT, "the queue is empty")
    issue = first_free(queue)
    if issue is None:
        return Step(Action.WAIT, f"{len(queue.ready)} ready, all tried, blocked or with a human")
    return Step(Action.OPEN_PULL, f"DRO-{issue.number}")
