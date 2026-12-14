"""Open agent pull requests and their review verdicts, read from GitHub's JSON (DRO-75).

Pure functions over what `gh api` returns, so the review stage and the Steward stage (DRO-77)
share one reading of "which PRs are ours, what HEAD is, which verdicts it has, which tier".
Stdlib only: the conveyor runs without the project's dependencies (no yaml, no merge_policy).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from conveyor.claim import BRANCH

VERDICT_CONTEXTS = ("qa", "ai-review", "security-review")
MERGE_POLICY = "merge-policy"
TIERS = ("low", "medium", "high", "critical")
# merge-policy's own status says which tier it applied, Linear risk label included:
# "Tier critical (path .github/CODEOWNERS): waiting for ai-review, qa, security-review".
_POLICY_TIER = re.compile(r"Tier (low|medium|high|critical) \(")
SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Verdict:
    state: str  # success | failure | pending | error
    creator: str
    description: str = ""


@dataclass(frozen=True)
class AgentPull:
    number: int
    node_id: str
    branch: str  # dro-42-upload-complete
    issue: str  # DRO-42
    sha: str  # HEAD, 40 hex
    draft: bool
    labels: frozenset[str] = frozenset()
    statuses: Mapping[str, Verdict] = field(default_factory=dict)

    def verdict(self, context: str, creators: Iterable[str]) -> str | None:
        """The latest state of `context` on HEAD if a trusted account posted it, else None."""
        found = self.statuses.get(context)
        return found.state if found and found.creator in set(creators) else None


def latest_statuses(statuses: Iterable[Mapping[str, Any]]) -> dict[str, Verdict]:
    """Newest status per context, from `commits/<sha>/statuses` (which lists newest first)."""
    latest: dict[str, Verdict] = {}
    for s in statuses:
        context = str(s.get("context", ""))
        if context and context not in latest:
            creator = str((s.get("creator") or {}).get("login", ""))
            latest[context] = Verdict(
                str(s.get("state", "")), creator, str(s.get("description") or "")
            )
    return latest


def parse_pull(data: Mapping[str, Any], repo: str, base: str = "main") -> AgentPull | None:
    """An `AgentPull` for an open PR into `base` from a `dro-<n>-*` branch of `repo` itself,
    else None (forks, other branches, closed PRs, malformed data)."""
    try:
        head, head_repo = data["head"], data["head"]["repo"] or {}
        branch, sha = str(head["ref"]), str(head["sha"])
        if (
            data.get("state") != "open"
            or data["base"]["ref"] != base
            or head_repo.get("full_name", "").lower() != repo.lower()
            or not (m := BRANCH.fullmatch(branch))
            or not SHA.fullmatch(sha)
        ):
            return None
        labels = frozenset(str(label["name"]) for label in data.get("labels") or ())
        return AgentPull(
            number=int(data["number"]),
            node_id=str(data.get("node_id", "")),
            branch=branch,
            issue=f"DRO-{m.group(1)}",
            sha=sha,
            draft=bool(data.get("draft")),
            labels=labels,
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def parse_pulls(items: Iterable[Mapping[str, Any]], repo: str) -> list[AgentPull]:
    """Agent PRs among `pulls?state=open`, oldest first (lowest number)."""
    found = (parse_pull(item, repo) for item in items)
    return sorted((p for p in found if p is not None), key=lambda p: p.number)


def tier_of(pr: AgentPull, policy_creators: Iterable[str] = ("github-actions[bot]",)) -> str | None:
    """The higher of the PR's `risk:*` label and the tier in merge-policy's status on HEAD
    (which also counts paths and the Linear risk label). None if neither is known: callers
    treat that as `high`, so Security runs when in doubt (an agent may raise a tier only)."""
    found: list[int] = []
    for label in pr.labels:
        name = label.lower().removeprefix("risk:").strip()
        if label.lower().startswith("risk:") and name in TIERS:
            found.append(TIERS.index(name))
    policy = pr.statuses.get(MERGE_POLICY)
    trusted = policy is not None and policy.creator in set(policy_creators)
    if trusted and policy and (m := _POLICY_TIER.match(policy.description)):
        found.append(TIERS.index(m.group(1)))
    return TIERS[max(found)] if found else None


def at_least(tier: str | None, floor: str) -> bool:
    """`tier` >= `floor`; an unknown tier counts as high."""
    return TIERS.index(tier or "high") >= TIERS.index(floor)


def required_contexts(pr: AgentPull) -> tuple[str, ...]:
    """The verdicts the conveyor collects on HEAD: QA and Reviewer always, Security from tier
    high (or an unknown tier). merge-policy needs no more than these for any tier."""
    if at_least(tier_of(pr), "high"):
        return VERDICT_CONTEXTS
    return VERDICT_CONTEXTS[:2]


def review_state(pr: AgentPull, creators: Iterable[str]) -> tuple[list[str], list[str]]:
    """(missing, failed) required contexts on HEAD. A context is missing unless a trusted
    account posted `success` or `failure` (`pending` and `error` count as missing). The Steward
    takes a PR only when nothing is missing and something failed."""
    trusted = tuple(creators)
    missing, failed = [], []
    for context in required_contexts(pr):
        state = pr.verdict(context, trusted)
        if state == "failure":
            failed.append(context)
        elif state != "success":
            missing.append(context)
    return missing, failed
