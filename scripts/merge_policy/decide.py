"""The pure decision: given the facts about a PR, which commit status `merge-policy` gets."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from merge_policy.policy import ChangedFile, Policy, Tier

State = Literal["pending", "success", "failure"]
FIX_ROUND_LIMIT_LABEL = "fix-round-2"
MAX_DESCRIPTION = 140  # GitHub's limit for a commit status description


@dataclass(frozen=True)
class Status:
    state: str  # success | failure | error | pending
    creator: str


@dataclass(frozen=True)
class PullRequestFacts:
    files: list[ChangedFile]
    labels: frozenset[str] = frozenset()  # PR labels and the Linear issue's labels
    statuses: dict[str, Status] = field(default_factory=dict)  # latest per context on HEAD
    author: str = ""
    approvers: frozenset[str] = frozenset()  # logins whose latest review on HEAD is APPROVED
    code_owners: frozenset[str] = frozenset()
    auto_merge_enabled: bool = False
    agents_paused: bool = False


@dataclass(frozen=True)
class Decision:
    state: State
    description: str
    tier: Tier

    def __post_init__(self) -> None:
        if len(self.description) > MAX_DESCRIPTION:
            object.__setattr__(self, "description", self.description[: MAX_DESCRIPTION - 1] + "…")


def label_tier(labels: frozenset[str]) -> Tier | None:
    """Highest tier named by a `risk:<tier>` label or a bare tier label, if any."""
    tiers = []
    for label in labels:
        name = label.lower().removeprefix("risk:").removeprefix("risk/").strip()
        if name.upper() in Tier.__members__:
            tiers.append(Tier.parse(name))
    return max(tiers) if tiers else None


def compute_tier(policy: Policy, facts: PullRequestFacts) -> tuple[Tier, str]:
    path_tier, path = policy.diff_tier(facts.files)
    reason = f"path {path}" if path else "no files"
    from_label = label_tier(facts.labels)
    if from_label is not None and from_label > path_tier:
        return from_label, f"risk label {from_label}"
    return path_tier, reason


def review_gaps(policy: Policy, facts: PullRequestFacts, tier: Tier) -> tuple[list[str], list[str]]:
    """The reviews that failed, and those the tier requires that are not `success` yet."""
    trusted = policy.trusted_status_creators
    statuses = {
        name: s for name, s in facts.statuses.items() if not trusted or s.creator in trusted
    }
    # A failed review blocks even when the tier does not require that review.
    reviews = sorted({n for names in policy.required_statuses.values() for n in names})
    failed = [n for n in reviews if n in statuses and statuses[n].state in {"failure", "error"}]
    missing = [
        n
        for n in policy.required_statuses[tier]
        if n not in statuses or statuses[n].state != "success"
    ]
    return failed, missing


def decide(policy: Policy, facts: PullRequestFacts) -> Decision:  # noqa: PLR0911 - one return per rule
    tier, reason = compute_tier(policy, facts)
    prefix = f"Tier {tier} ({reason}): "

    if facts.agents_paused:
        return Decision("pending", prefix + "agents are paused (AGENTS_PAUSED)", tier)

    failed, missing = review_gaps(policy, facts, tier)
    if failed:
        names = ", ".join(failed)
        if FIX_ROUND_LIMIT_LABEL in facts.labels:
            return Decision(
                "failure",
                prefix + f"{names} failed after {FIX_ROUND_LIMIT_LABEL}; add needs-human",
                tier,
            )
        return Decision("failure", prefix + f"{names} failed; a fix round is needed", tier)

    if tier is Tier.CRITICAL and facts.auto_merge_enabled:
        return Decision("failure", prefix + "critical PRs never auto-merge; disable it", tier)

    if missing:
        return Decision("pending", prefix + "waiting for " + ", ".join(missing), tier)

    if tier is Tier.CRITICAL:
        # Until DRO-3, agents open PRs under the code owner's own account, and GitHub does not
        # let an author approve their own PR. Then the human gate is the code owner merging by
        # hand: auto-merge is never enabled for critical (checked above).
        owner_authored = facts.author in facts.code_owners
        if not owner_authored and not (facts.approvers & facts.code_owners):
            return Decision("pending", prefix + "waiting for a Code Owner approval", tier)
        return Decision("success", prefix + "reviews passed; a Code Owner merges by hand", tier)

    return Decision("success", prefix + "required reviews passed", tier)
