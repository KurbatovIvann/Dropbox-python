"""Read what the controller decides on: pull requests from GitHub, the queue from Linear."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from merge_policy.controller.actions import AGENT_BRANCH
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
RUN_CONTEXT = "agent-run"  # the status that records each start of an agent
RUN_TEXT = re.compile(r"(refused )?(start author|start review|start repair), attempt (\d+)")
QUEUE_LABEL = "agent-cloud"
LOCAL_QUEUE_LABEL = "agent-ready"  # the local conveyor's; an issue with both is left to it
GREEN = {"success", "neutral", "skipped"}  # what GitHub itself lets through

CLOSED = {"completed", "canceled", "duplicate"}  # types of a Linear state
TEXT_QUERY = "query($id: String!) { issue(id: $id) { title description } }"
STATE_QUERY = "query($id: String!) { issue(id: $id) { state { type } } }"
QUEUE_QUERY = """
query($project: String!, $label: String!) {
  projects(filter: {name: {eq: $project}}) { nodes { labels { nodes { name } } } }
  ready: issues(first: 50, filter: {
    project: {name: {eq: $project}}, state: {name: {eq: "Todo"}},
    labels: {some: {name: {eq: $label}}}
  }) { nodes {
    number title priority labels { nodes { name } }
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


def is_ours(pr: dict[str, Any]) -> bool:
    """Opened by the controller itself. People cannot fake it: the author is the bot."""
    return bool(pr["head"]["ref"].startswith(AGENT_BRANCH) and pr["user"]["login"] == BOT)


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
        ours=is_ours(pr),
        empty=pr["changed_files"] == 0,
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
    records = [  # newest first
        (match, status)
        for status in gh.get_all(f"commits/{sha}/statuses")
        if status["context"] == RUN_CONTEXT
        and (status["creator"] or {}).get("login") == BOT  # anyone else's is a forgery
        and (match := RUN_TEXT.match(status["description"] or ""))
    ]
    if not records:
        return None
    (refused, action, attempt), last = records[0][0].groups(), records[0][1]
    at = _time(last["created_at"])
    if not refused:
        return Run(Action(action), int(attempt), at, ended=last["state"] != "pending")
    # A refused attempt is made again under the same number, so its first record is the start.
    same = [status for match, status in records if match.groups()[1:] == (action, attempt)]
    since = _time(same[-1]["created_at"])
    return Run(Action(action), int(attempt) - 1, at, ended=True, refused_since=since)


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


@dataclass(frozen=True)
class Job:
    """What a session has to know about its pull request."""

    number: int
    branch: str
    sha: str
    issue_text: str


def job(pr: dict[str, Any], sha: str, linear_key: str) -> Job:
    issue = issue_ref(pr)
    if issue is None:
        raise SourceError("the title and the branch name no Linear issue")
    found = _linear(TEXT_QUERY, {"id": issue}, linear_key)["issue"]
    text = f"{issue}: {found['title']}\n\n{found['description'] or ''}"
    return Job(pr["number"], pr["head"]["ref"], sha, text)


def recent_starts(gh: GitHub, now: datetime) -> int:
    """How many sessions the controller started in the last 24 hours, on open and closed ones.

    Each start is recorded as `pending`, and a refused one gets an `error` on top.
    """
    since = now - timedelta(hours=24)
    starts = 0
    for pr in gh.get("pulls?state=all&sort=updated&direction=desc&per_page=100"):
        if _time(pr["updated_at"]) < since or not is_ours(pr):
            continue
        for commit in gh.get_all(f"pulls/{pr['number']}/commits"):
            states = [
                status["state"]
                for status in gh.get_all(f"commits/{commit['sha']}/statuses")
                if status["context"] == RUN_CONTEXT and _time(status["created_at"]) > since
            ]
            starts += states.count("pending") - states.count("error")
    return starts


def queue(gh: GitHub, project: str, linear_key: str, paused: bool) -> Queue:
    data = _linear(QUEUE_QUERY, {"project": project, "label": QUEUE_LABEL}, linear_key)
    if not data["projects"]["nodes"]:
        raise SourceError(f"Linear has no project {project}")
    labels = {n["name"] for p in data["projects"]["nodes"] for n in p["labels"]["nodes"]}
    return Queue(
        ready=tuple(
            _issue(gh, node)
            for node in data["ready"]["nodes"]
            if LOCAL_QUEUE_LABEL not in {label["name"] for label in node["labels"]["nodes"]}
        ),
        paused=paused or "agents-paused" in labels,
    )


def _issue(gh: GitHub, node: dict[str, Any]) -> Issue:
    owner = gh.repo.split("/")[0]
    tried = gh.get(f"pulls?state=all&head={owner}:{AGENT_BRANCH}{node['number']}")
    return Issue(
        number=node["number"],
        title=node["title"],
        tried=bool(tried),
        priority=int(node["priority"]),
        needs_human="needs-human" in {label["name"] for label in node["labels"]["nodes"]},
        open_blockers=tuple(
            relation["issue"]["identifier"]
            for relation in node["inverseRelations"]["nodes"]
            if relation["type"] == "blocks" and relation["issue"]["state"]["type"] != "completed"
        ),
    )
