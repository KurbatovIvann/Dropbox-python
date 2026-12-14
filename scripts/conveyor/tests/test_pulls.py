"""Reading agent PRs and their verdicts from GitHub's JSON (DRO-75)."""

from typing import Any

import pytest

from conveyor.pulls import (
    AgentPull,
    Verdict,
    at_least,
    latest_statuses,
    parse_pull,
    parse_pulls,
    required_contexts,
    review_state,
    tier_of,
)

REPO = "KurbatovIvann/Dropbox-python"
SHA = "c" * 40
BOT = "dropbox-python-agent[bot]"


def raw(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "number": 12,
        "node_id": "PR_x",
        "state": "open",
        "draft": True,
        "labels": [{"name": "risk:high"}, {"name": "preview"}],
        "base": {"ref": "main"},
        "head": {"ref": "dro-80-download", "sha": SHA, "repo": {"full_name": REPO}},
    }
    data.update(over)
    return data


def test_parse_an_agent_pull() -> None:
    pr = parse_pull(raw(), REPO)
    assert pr == AgentPull(
        12, "PR_x", "dro-80-download", "DRO-80", SHA, True, frozenset({"risk:high", "preview"})
    )


@pytest.mark.parametrize(
    "over",
    [
        {"state": "closed"},
        {"base": {"ref": "release"}},
        {"head": {"ref": "dro-80-download", "sha": SHA, "repo": {"full_name": "evil/fork"}}},
        {"head": {"ref": "dro-80-download", "sha": SHA, "repo": None}},
        {"head": {"ref": "claude/project-thread-x", "sha": SHA, "repo": {"full_name": REPO}}},
        {"head": {"ref": "dro-80-download", "sha": "short", "repo": {"full_name": REPO}}},
        {"head": None},
    ],
)
def test_other_pulls_are_ignored(over: dict[str, Any]) -> None:
    assert parse_pull(raw(**over), REPO) is None


def test_parse_pulls_sorts_by_number() -> None:
    pulls = parse_pulls([raw(number=9), raw(number=3), raw(state="closed")], REPO)
    assert [p.number for p in pulls] == [3, 9]


def test_latest_status_per_context_wins() -> None:
    statuses = latest_statuses(
        [
            {"context": "qa", "state": "failure", "creator": {"login": BOT}},
            {"context": "qa", "state": "success", "creator": {"login": BOT}},
            {"context": "ai-review", "state": "success", "creator": None},
        ]
    )
    assert statuses["qa"] == Verdict("failure", BOT)
    assert statuses["ai-review"] == Verdict("success", "")


def pr_with(
    statuses: dict[str, Verdict] | None = None,
    labels: frozenset[str] = frozenset(),
    files: tuple[str, ...] | None = ("backend/dbx/api/files.py",),
) -> AgentPull:
    return AgentPull(1, "n", "dro-1-x", "DRO-1", SHA, True, labels, statuses or {}, files)


def policy(tier: str, creator: str = "dropbox-python-agent[bot]") -> Verdict:
    return Verdict("pending", creator, f"Tier {tier} (risk label {tier}): waiting for qa")


def test_tier_from_merge_policy_and_labels() -> None:
    assert tier_of(pr_with({"merge-policy": policy("medium")})) == "medium"
    raised = pr_with({"merge-policy": policy("low")}, frozenset({"risk:critical"}))
    assert tier_of(raised) == "critical"
    assert tier_of(pr_with({"merge-policy": policy("low")}, frozenset({"high"}))) == "high"
    assert tier_of(pr_with({"merge-policy": policy("high")}, frozenset({"risk:low"}))) == "high"
    # A merge-policy status from anyone else does not count.
    assert tier_of(pr_with({"merge-policy": policy("low", "someone")})) is None


@pytest.mark.parametrize(
    ("statuses", "labels", "files"),
    [
        # No merge-policy status: a low label must not stand in for it (review of #48).
        ({}, frozenset({"risk:low"}), ("a.py",)),
        ({}, frozenset({"medium"}), ("a.py",)),
        # The PR changes workflows: its own copy could post a low merge-policy status.
        ({"merge-policy": policy("low")}, frozenset(), (".github/workflows/ci.yml", "a.py")),
        # Changed files unknown.
        ({"merge-policy": policy("low")}, frozenset(), None),
        # Unparseable description.
        (
            {"merge-policy": Verdict("pending", "dropbox-python-agent[bot]", "Cannot evaluate")},
            (),
            (),
        ),
    ],
)
def test_untrusted_tier_is_unknown(
    statuses: dict[str, Verdict], labels: frozenset[str], files: tuple[str, ...] | None
) -> None:
    pr = pr_with(statuses, frozenset(labels), files)
    assert tier_of(pr) is None
    assert required_contexts(pr) == ("qa", "ai-review", "security-review")


def test_unknown_tier_counts_as_high() -> None:
    assert (
        at_least(None, "high") and not at_least("medium", "high") and at_least("critical", "high")
    )
    assert required_contexts(pr_with()) == ("qa", "ai-review", "security-review")
    # Security runs on every tier (review of #48, round 2): a known low tier changes nothing.
    assert required_contexts(pr_with({"merge-policy": policy("low")})) == (
        "qa",
        "ai-review",
        "security-review",
    )


def test_review_state_trusts_only_the_bot() -> None:
    pr = pr_with(
        {
            "qa": Verdict("success", BOT),
            "ai-review": Verdict("failure", "someone"),
            "security-review": Verdict("failure", BOT),
        }
    )
    assert review_state(pr, (BOT,)) == (["ai-review"], ["security-review"])


def test_merge_policy_tier_counts_only_from_the_agent_bot() -> None:
    """From DRO-90 on merge-policy posts as the agent bot; github-actions[bot] can be any
    workflow run on the same sha."""
    assert tier_of(pr_with({"merge-policy": policy("medium")})) == "medium"
    assert tier_of(pr_with({"merge-policy": policy("medium", "github-actions[bot]")})) is None
