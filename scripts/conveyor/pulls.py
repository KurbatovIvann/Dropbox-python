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
# A PR that changes workflows runs its own copy of them on `pull_request`, and any of them can
# post a `merge-policy` status as github-actions[bot] (review of #48): its tier is not trusted.
WORKFLOW_PATHS = (".github/",)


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
    # Changed paths as GitHub lists them; None while unknown (then the tier counts as high).
    files: tuple[str, ...] | None = None
    # Tiers named by EVERY merge-policy status on HEAD, from any creator, oldest included: a
    # later forged "Tier low" must not hide an earlier "Tier critical" (review of #47, round 4).
    policy_tiers: tuple[str, ...] = ()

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


def policy_tiers(statuses: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """Every tier any `merge-policy` status on a commit names, in listing order."""
    found = []
    for s in statuses:
        if s.get("context") == MERGE_POLICY and (
            m := _POLICY_TIER.match(str(s.get("description") or ""))
        ):
            found.append(m.group(1))
    return tuple(found)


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


def label_tier(labels: Iterable[str]) -> int | None:
    """Highest tier named by a `risk:<tier>` or bare `<tier>` label (as merge-policy reads them)."""
    found = [
        TIERS.index(name)
        for label in labels
        if (name := label.lower().removeprefix("risk:").removeprefix("risk/").strip()) in TIERS
    ]
    return max(found) if found else None


# merge-policy posts as the agent bot from DRO-90 on (its key lives in a main-only environment).
POLICY_CREATORS = ("dropbox-python-agent[bot]",)


def tier_of(pr: AgentPull, policy_creators: Iterable[str] = POLICY_CREATORS) -> str | None:
    """The tier the review stage trusts, or None (callers treat None as high).

    The base is merge-policy's own status on HEAD (`Tier <x> (...)`), which counts paths and the
    Linear risk label. It is trusted only if the agent bot posted it (DRO-90) AND the PR changes no
    workflow (else the PR's own workflows could post a lower one) AND the changed files are
    known. Labels only raise a known tier; they never replace an unknown one. The tier only
    informs prompts: no decision depends on it (see required_contexts)."""
    policy = pr.statuses.get(MERGE_POLICY)
    if (
        policy is None
        or policy.creator not in set(policy_creators)
        or pr.files is None
        or any(f.startswith(WORKFLOW_PATHS) for f in pr.files)
        or not (m := _POLICY_TIER.match(policy.description))
    ):
        return None
    base = TIERS.index(m.group(1))
    raised = label_tier(pr.labels)
    return TIERS[max(base, raised if raised is not None else base)]


def at_least(tier: str | None, floor: str) -> bool:
    """`tier` >= `floor`; an unknown tier counts as high."""
    return TIERS.index(tier or "high") >= TIERS.index(floor)


def required_contexts(pr: AgentPull) -> tuple[str, ...]:
    """The verdicts the conveyor collects on HEAD: all three, on every tier.

    Security runs on every tier (review of #48, round 2): a commit status belongs to a commit,
    not to a PR, so any workflow run on the same sha (another PR's copy, an `on: push` branch
    workflow) can post a github-actions[bot] `merge-policy` status with a lower tier, and the
    conveyor cannot read the Linear risk label itself. An extra Security verdict costs one
    session; merge-policy ignores it below tier high. tier_of() only informs the prompts."""
    del pr  # one rule for every PR
    return VERDICT_CONTEXTS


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
