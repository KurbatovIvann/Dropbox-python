"""Read what the controller decides on: pull requests from GitHub, the queue from Linear."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from merge_policy.controller.steps import Action, Check, Issue, PullState, Queue, Run
from merge_policy.decide import compute_tier, review_gaps
from merge_policy.policy import Policy
from merge_policy.sources import LINEAR_API, GitHub, SourceError, _request, collect

GATE = "merge-policy"  # computed here from the same facts, so not waited for as a check
RUN_CONTEXT = "agent-run"  # the status that will record each run once the controller acts
RUN_TEXT = re.compile(r"(start review|start repair), attempt (\d+)")
GREEN = {"success", "neutral", "skipped"}  # what GitHub itself lets through

QUEUE_QUERY = """
query($project: String!) {
  projects(filter: {name: {eq: $project}}) { nodes { labels { nodes { name } } } }
  active: issues(first: 50, filter: {
    project: {name: {eq: $project}}, state: {name: {eq: "In Progress"}}
  }) { nodes { number } }
  ready: issues(first: 50, filter: {
    project: {name: {eq: $project}}, state: {name: {eq: "Todo"}},
    labels: {some: {name: {eq: "agent-ready"}}}
  }) { nodes {
    number priority labels { nodes { name } }
    inverseRelations { nodes { type issue { identifier state { type } } } }
  } }
}
"""


def required_checks(gh: GitHub) -> frozenset[str]:
    """The checks the live ruleset requires, so this list cannot drift from the real one."""
    names = {
        check["context"]
        for rule in gh.get("rules/branches/main")
        if rule["type"] == "required_status_checks"
        for check in rule["parameters"]["required_status_checks"]
    } - {GATE}
    if not names:
        raise SourceError("the ruleset of main requires no CI checks")
    return frozenset(names)


def not_ours(pr: dict[str, Any], repo: str) -> str | None:
    """Why the controller leaves this pull request alone, if it does."""
    head = pr["head"]["repo"]
    if head is None or head["full_name"].lower() != repo.lower():
        return "from a fork"
    if pr["user"]["login"] == "dependabot[bot]":
        return "Dependabot looks after it"
    return None


@dataclass(frozen=True)
class Rules:
    """What is the same for every pull request in one run."""

    policy: Policy
    required_checks: frozenset[str]
    code_owners: frozenset[str]
    linear_key: str
    paused: bool


def pull_state(gh: GitHub, rules: Rules, number: int) -> PullState:
    pr = gh.get(f"pulls/{number}")  # only the single endpoint has `mergeable`
    sha = pr["head"]["sha"]
    facts = collect(gh, pr, rules.code_owners, rules.linear_key, rules.paused)
    tier = compute_tier(rules.policy, facts)[0]
    failed, missing = review_gaps(rules.policy, facts, tier)
    rounds = [n for n in (1, 2) if f"fix-round-{n}" in facts.labels]
    return PullState(
        tier=tier,
        head_at=_time(gh.get(f"commits/{sha}")["commit"]["committer"]["date"]),
        required_checks=rules.required_checks,
        checks=_checks(gh, sha),
        failed_reviews=tuple(failed),
        missing_reviews=tuple(missing),
        draft=pr["draft"],
        auto_merge=facts.auto_merge_enabled,
        paused=rules.paused,
        needs_human="needs-human" in facts.labels,
        fix_rounds=max(rounds, default=0),
        mergeable=pr["mergeable"],
        behind=gh.get(f"compare/main...{sha}")["behind_by"] > 0,
        run=_last_run(gh, sha),
    )


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _checks(gh: GitHub, sha: str) -> dict[str, Check]:
    found = gh.get(f"commits/{sha}/check-runs?filter=latest&per_page=100")
    if found["total_count"] > len(found["check_runs"]):
        raise SourceError(f"{sha}: more than 100 checks")
    checks: dict[str, Check] = {}
    for run in sorted(found["check_runs"], key=lambda r: r["id"]):  # the newest wins
        if run["status"] != "completed":
            checks[run["name"]] = Check.RUNNING
        else:
            checks[run["name"]] = Check.GREEN if run["conclusion"] in GREEN else Check.RED
    return checks


def _last_run(gh: GitHub, sha: str) -> Run | None:
    for status in gh.get_all(f"commits/{sha}/statuses"):  # newest first
        text = RUN_TEXT.match(status["description"] or "")
        if status["context"] == RUN_CONTEXT and text:
            return Run(Action(text[1]), int(text[2]), _time(status["created_at"]))
    return None


def queue(project: str, linear_key: str, paused: bool) -> Queue:
    body = {"query": QUEUE_QUERY, "variables": {"project": project}}
    answer = _request(LINEAR_API, "", body, linear_key)
    data = answer.get("data")
    if answer.get("errors") or not data or not data["projects"]["nodes"]:
        raise SourceError(f"Linear project {project} not read: {answer.get('errors')}")
    labels = {n["name"] for p in data["projects"]["nodes"] for n in p["labels"]["nodes"]}
    return Queue(
        ready=tuple(_issue(node) for node in data["ready"]["nodes"]),
        in_progress=len(data["active"]["nodes"]),
        paused=paused or "agents-paused" in labels,
    )


def _issue(node: dict[str, Any]) -> Issue:
    return Issue(
        number=node["number"],
        priority=int(node["priority"]),
        needs_human="needs-human" in {label["name"] for label in node["labels"]["nodes"]},
        open_blockers=tuple(
            relation["issue"]["identifier"]
            for relation in node["inverseRelations"]["nodes"]
            if relation["type"] == "blocks" and relation["issue"]["state"]["type"] != "completed"
        ),
    )
