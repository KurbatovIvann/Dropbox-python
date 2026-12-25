"""The controller against real moments of finished pull requests, then against failures.

The moments come from the GitHub history of PRs #73 (DRO-80), #86 and #89 (DRO-31) and #111
(DRO-117). Times are UTC. "Updated" marks a moment as it would have been had the branch been
brought up to date, because the old conveyor never did that.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from merge_policy.controller.steps import (
    Action,
    Check,
    Issue,
    PullState,
    Queue,
    Run,
    next_issue,
    next_step,
)
from merge_policy.policy import Tier

NAMES = frozenset({"lint", "typecheck", "test-backend", "test-frontend", "security"})
GREEN = dict.fromkeys(NAMES, Check.GREEN)
STARTED = dict.fromkeys(NAMES, Check.RUNNING)
BACKEND_RUNS = GREEN | {"test-backend": Check.RUNNING}
LINT_RED = GREEN | {"lint": Check.RED}
ALL_THREE = ("ai-review", "qa", "security-review")
TWO = ("ai-review", "qa")


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def pull(head_at: str, tier: Tier = Tier.HIGH, **facts: object) -> PullState:
    return PullState(tier, at(head_at), at(head_at), NAMES, **facts)  # type: ignore[arg-type]


FIRST_80 = pull("2026-12-23T16:40:57", behind=True, missing_reviews=ALL_THREE)
FIRST_31 = pull("2026-12-23T18:24:22", Tier.MEDIUM, missing_reviews=TWO)
TESTED_31 = pull("2026-12-23T18:39:06", Tier.MEDIUM, checks=LINT_RED)
FIRST_117 = pull("2026-12-24T18:48:32", missing_reviews=ALL_THREE)

HISTORY = [
    # DRO-80: the branch was behind main from its first minute, and nothing updated it.
    ("16:58:30", replace(FIRST_80, checks=STARTED), Action.UPDATE_BRANCH),
    ("17:05:00", replace(FIRST_80, checks=GREEN), Action.UPDATE_BRANCH),
    # The old conveyor marked it ready here, and it hung.
    (
        "17:15:00",
        pull("2026-12-23T17:09:09", behind=True, checks=GREEN),
        Action.UPDATE_BRANCH,
    ),
    (
        "17:20:30",
        pull(
            "2026-12-23T17:20:03",
            checks=STARTED,
            missing_reviews=ALL_THREE,
            draft=False,
            auto_merge=True,
        ),
        Action.WAIT,
    ),
    (
        "17:22:00",
        pull("2026-12-23T17:20:03", checks=BACKEND_RUNS, draft=False, auto_merge=True),
        Action.WAIT,
    ),
    (
        "17:23:13",
        pull("2026-12-23T17:20:03", checks=GREEN, draft=False, auto_merge=True),
        Action.MERGING,
    ),
    # DRO-31: lint was red from the first commit.
    ("18:25:10", replace(FIRST_31, behind=True, checks=STARTED), Action.UPDATE_BRANCH),
    # Updated. The old conveyor started three reviews here.
    ("18:32:00", replace(FIRST_31, checks=LINT_RED), Action.START_REPAIR),
    # Updated. All reviews are green and lint is not.
    ("18:43:00", TESTED_31, Action.START_REPAIR),
    # Updated. The next morning it was marked ready with lint still red, and a person found it.
    ("2026-12-24T08:20:00", replace(TESTED_31, draft=False, auto_merge=True), Action.CALL_HUMAN),
    (
        "2026-12-24T08:23:00",
        replace(TESTED_31, draft=False, auto_merge=True, needs_human=True),
        Action.WAIT,
    ),
    # Its replacement, PR #89.
    (
        "2026-12-24T08:27:10",
        pull("2026-12-24T08:25:39", Tier.MEDIUM, checks=STARTED, missing_reviews=TWO),
        Action.WAIT,
    ),
    (
        "2026-12-24T08:28:20",
        pull("2026-12-24T08:25:39", Tier.MEDIUM, checks=BACKEND_RUNS, draft=False),
        Action.WAIT,
    ),
    # DRO-117, the pilot: each step below is what a person started by hand.
    ("2026-12-24T18:49:20", replace(FIRST_117, checks=STARTED), Action.WAIT),
    ("2026-12-24T18:51:40", replace(FIRST_117, checks=GREEN), Action.START_REVIEW),
    ("2026-12-24T18:54:20", pull("2026-12-24T18:48:32", checks=GREEN), Action.MARK_READY),
    (
        "2026-12-24T18:55:27",
        pull("2026-12-24T18:48:32", checks=GREEN, draft=False),
        Action.ENABLE_AUTO_MERGE,
    ),
]


@pytest.mark.parametrize(("moment", "state", "expected"), HISTORY)
def test_history(moment: str, state: PullState, expected: Action) -> None:
    now = at(moment if "T" in moment else f"2026-12-23T{moment}")
    assert next_step(state, now).action is expected


NOW = at("2026-12-24T12:00:00")
WAITING = PullState(Tier.HIGH, NOW, NOW, NAMES, checks=GREEN, missing_reviews=ALL_THREE)
DONE = PullState(Tier.HIGH, NOW, NOW, NAMES, checks=GREEN)


def started(action: Action, attempt: int, minutes_ago: int) -> Run:
    return Run(action, attempt, NOW - timedelta(minutes=minutes_ago))


REVIEW, REPAIR = Action.START_REVIEW, Action.START_REPAIR

FAILURES = [
    ("a second event for a running review", {"run": started(REVIEW, 1, 5)}, Action.WAIT),
    ("a killed session is replaced", {"run": started(REVIEW, 1, 61)}, REVIEW),
    (
        "a finished run is not a running one",
        {"run": replace(started(REVIEW, 1, 5), ended=True), "failed_reviews": ("qa",)},
        REPAIR,
    ),
    ("killed twice", {"run": started(REVIEW, 2, 61)}, Action.CALL_HUMAN),
    ("main moves under a running review", {"run": started(REVIEW, 1, 5), "behind": True}, "wait"),
    (
        "a dead review does not use up repairs",
        {"run": started(REVIEW, 2, 61), "checks": LINT_RED},
        REPAIR,
    ),
    ("a conflict", {"mergeable": False, "checks": {}}, REPAIR),
    ("a conflict not computed yet", {"mergeable": None}, Action.WAIT),
    ("a failed review", {"failed_reviews": ("qa",)}, REPAIR),
    (
        "a failed review outlives a move of main",
        {"failed_reviews": ("qa",), "behind": True},
        REPAIR,
    ),
    ("a left-over gets no work", {"issue_closed": True, "behind": True}, Action.LEFT_OVER),
    ("the second fix round", {"failed_reviews": ("qa",), "fix_rounds": 1}, REPAIR),
    ("no third fix round", {"failed_reviews": ("qa",), "fix_rounds": 2}, Action.CALL_HUMAN),
    ("a red CI after two rounds", {"checks": LINT_RED, "fix_rounds": 2}, Action.CALL_HUMAN),
    ("a commit seconds old has no CI yet", {"checks": {}}, Action.WAIT),
    (
        "CI never started",
        {"checks": {}, "updated_at": NOW - timedelta(minutes=31)},
        Action.CALL_HUMAN,
    ),
    ("paused", {"paused": True, "checks": LINT_RED}, Action.WAIT),
]


@pytest.mark.parametrize(("name", "facts", "expected"), FAILURES)
def test_failures(name: str, facts: dict[str, object], expected: Action) -> None:
    state = replace(WAITING, **facts)  # type: ignore[arg-type]
    assert next_step(state, NOW).action == expected, name


def test_a_critical_pull_request_goes_to_the_owner() -> None:
    critical = replace(DONE, tier=Tier.CRITICAL)
    assert next_step(critical, NOW).action is Action.MARK_READY
    assert next_step(replace(critical, draft=False), NOW).action is Action.ASK_OWNER


@pytest.mark.parametrize(
    "facts",
    [
        {"missing_reviews": ALL_THREE},
        {"checks": LINT_RED},
        {"draft": False, "tier": Tier.CRITICAL},
        {"draft": False, "auto_merge": True},
        {"issue_closed": True},
    ],
)
def test_nobody_waits_for_ever(facts: dict[str, object]) -> None:
    state = replace(DONE, **facts)  # type: ignore[arg-type]
    late = NOW + timedelta(hours=6, minutes=1)
    assert next_step(state, NOW + timedelta(hours=5)).action is not Action.CALL_HUMAN
    assert next_step(state, late).action is Action.CALL_HUMAN
    assert next_step(replace(state, needs_human=True), late).action is Action.WAIT


def test_an_old_pull_request_still_gets_its_own_steps() -> None:
    late = NOW + timedelta(days=3)
    assert next_step(replace(DONE, behind=True), late).action is Action.UPDATE_BRANCH
    assert next_step(DONE, late).action is Action.MARK_READY


def test_the_reason_names_the_attempt() -> None:
    state = replace(WAITING, run=started(REVIEW, 1, 61))
    assert next_step(state, NOW).reason.endswith("(attempt 2)")


def test_the_most_urgent_free_issue_starts() -> None:
    ready = (
        Issue(5),
        Issue(9, priority=2),
        Issue(8, priority=2),
        Issue(1, priority=1, needs_human=True),
        Issue(2, priority=1, open_blockers=("DRO-3",)),
        Issue(3, priority=1, tried=True),
    )
    step = next_issue(Queue(ready))
    assert (step.action, step.reason) == (Action.OPEN_PULL, "DRO-8")


@pytest.mark.parametrize(
    "queue",
    [
        Queue(),
        Queue((Issue(1),), in_progress=1),
        Queue((Issue(1),), paused=True),
        Queue((Issue(1, open_blockers=("DRO-3",)),)),
    ],
)
def test_nothing_starts(queue: Queue) -> None:
    assert next_issue(queue).action is Action.WAIT


EMPTY = replace(WAITING, ours=True, empty=True, missing_reviews=ALL_THREE)


def test_an_empty_pull_request_gets_an_author_before_ci_matters() -> None:
    step = next_step(EMPTY, NOW)
    assert (step.action, step.attempt) == (Action.START_AUTHOR, 1)
    assert next_step(replace(EMPTY, ours=False), NOW).action is not Action.START_AUTHOR
    running = replace(EMPTY, run=started(Action.START_AUTHOR, 1, 5))
    assert next_step(running, NOW).action is Action.WAIT
    silent = replace(EMPTY, run=started(Action.START_AUTHOR, 2, 61))
    assert next_step(silent, NOW).action is Action.CALL_HUMAN


def test_a_review_is_over_with_its_last_verdict() -> None:
    state = replace(DONE, run=started(REVIEW, 1, 5))
    assert next_step(replace(state, missing_reviews=("qa",)), NOW).action is Action.WAIT
    assert next_step(state, NOW).action is Action.MARK_READY
    failed = replace(state, missing_reviews=("qa",), failed_reviews=("qa",))
    assert next_step(failed, NOW).action is Action.START_REPAIR


def test_a_second_attempt_is_the_same_fix_round() -> None:
    failed = replace(DONE, missing_reviews=("qa",), failed_reviews=("qa",), fix_rounds=1)
    first = next_step(failed, NOW)
    assert (first.action, first.attempt, first.fix_round) == (Action.START_REPAIR, 1, 2)
    died = replace(failed, fix_rounds=2, run=started(Action.START_REPAIR, 1, 61))
    again = next_step(died, NOW)
    assert (again.action, again.attempt, again.fix_round) == (Action.START_REPAIR, 2, 0)
    assert next_step(replace(died, run=None), NOW).action is Action.CALL_HUMAN


def test_a_refused_start_waits_and_does_not_count() -> None:
    run = Run(Action.START_AUTHOR, 0, NOW, ended=True, refused_since=NOW)
    refused = replace(EMPTY, run=run, quiet_since=NOW - timedelta(days=1))
    assert next_step(refused, NOW).action is Action.WAIT
    later = next_step(refused, NOW + timedelta(minutes=31))
    assert (later.action, later.attempt) == (Action.START_AUTHOR, 1)
    assert next_step(refused, NOW + timedelta(hours=7)).action is Action.CALL_HUMAN


def test_a_long_pause_does_not_call_a_human_for_work_that_can_start() -> None:
    late = NOW + timedelta(days=1)
    assert next_step(EMPTY, late).action is Action.START_AUTHOR
