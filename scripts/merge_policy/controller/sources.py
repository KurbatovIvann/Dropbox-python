"""Read what the controller decides on: pull requests from GitHub, the queue from Linear."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from merge_policy.controller.steps import Action, Check, Issue, PullState, Queue, Run
from merge_policy.decide import compute_tier, review_gaps
from merge_policy.policy import Policy
from merge_policy.sources import (
    LINEAR_API,
    GitHub,
    SourceError,
    _request,
    collect,
    issue_ref,
)

GATE = "merge-policy"  # computed here from the same facts, so not waited for as a check
BOT = "dropbox-python-agent[bot]"
RUN_CONTEXT = "agent-run"  # the status that will record each run once the controller starts agents
RUN_TEXT = re.compile(r"(start review|start repair), attempt (\d+)")
GREEN = {"success", "neutral", "skipped"}  # what GitHub itself lets through

CLOSED = {"completed", "canceled", "duplicate"}  # types of a Linear state
STATE_QUERY = "query($id: String!) { issue(id: $id) { state { type } } }"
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
        updated_at=_time(pr["updated_at"]),
        quiet_since=_quiet_since(gh, pr),
        required_checks=rules.required_checks,
        checks=_checks(gh, sha),
        failed_reviews=tuple(failed),
        missing_reviews=tuple(missing),
        draft=pr["draft"],
        auto_merge=facts.auto_merge_enabled,
        paused=rules.paused,
        needs_human="needs-human" in facts.labels,
        issue_closed=_issue_closed(issue_ref(pr), rules.linear_key),
        fix_rounds=max(rounds, default=0),
        mergeable=pr["mergeable"],
        behind=gh.get(f"compare/main...{sha}")["behind_by"] > 0,
        run=_last_run(gh, sha),
        sha=sha,
    )


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _quiet_since(gh: GitHub, pr: dict[str, Any]) -> datetime:
    """The last event, without the controller's own updates of the branch.

    With them, a pull request nobody works on would look alive every time main moves.
    """
    times = [pr["created_at"]]
    for event in gh.get_all(f"issues/{pr['number']}/timeline"):
        if event["event"] == "committed":
            # Agents may commit under the bot's name too, but only GitHub's own server is the
            # committer of an update.
            if (event["author"]["name"], event["committer"]["name"]) != (BOT, "GitHub"):
                times.append(event["committer"]["date"])
        elif time := event.get("created_at") or event.get("submitted_at"):
            times.append(time)
    return max(map(_time, times))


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
    """A run is `pending` while it works; any other state closes it, with the same text."""
    for status in gh.get_all(f"commits/{sha}/statuses"):  # newest first
        text = RUN_TEXT.match(status["description"] or "")
        by_bot = (status["creator"] or {}).get("login") == BOT  # anyone else's is a forgery
        if status["context"] == RUN_CONTEXT and by_bot and text:
            ended = status["state"] != "pending"
            return Run(Action(text[1]), int(text[2]), _time(status["created_at"]), ended)
    return None


def _linear(query: str, variables: dict[str, str], key: str) -> dict[str, Any]:
    answer = _request(LINEAR_API, "", {"query": query, "variables": variables}, key)
    data: dict[str, Any] | None = answer.get("data")
    if answer.get("errors") or not data:
        raise SourceError(f"Linear did not answer: {answer.get('errors')}")
    return data


def _issue_closed(issue: str | None, linear_key: str) -> bool:
    if issue is None:
        return False
    found = _linear(STATE_QUERY, {"id": issue}, linear_key)["issue"]
    return found["state"]["type"] in CLOSED


def queue(project: str, linear_key: str, paused: bool) -> Queue:
    data = _linear(QUEUE_QUERY, {"project": project}, linear_key)
    if not data["projects"]["nodes"]:
        raise SourceError(f"Linear has no project {project}")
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
