"""What the controller reads from GitHub and Linear, what it prints and what it does."""

import io
import json
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from typing import Any

import pytest

from merge_policy import sources as gate_sources
from merge_policy.controller import __main__ as cli
from merge_policy.controller import actions, sessions, sources
from merge_policy.controller.sources import (
    Rules,
    not_ours,
    pull_state,
    queue,
    required_checks,
)
from merge_policy.controller.steps import Action, Check, Issue, Run
from merge_policy.policy import Policy, Tier
from merge_policy.sources import GitHub, SourceError

ROOT = Path(__file__).resolve().parents[3]
SHA = "abc123"
RULESET = [
    {"type": "deletion"},
    {
        "type": "required_status_checks",
        "parameters": {
            "required_status_checks": [{"context": "lint"}, {"context": "merge-policy"}]
        },
    },
]


def pr(**kw: Any) -> dict[str, Any]:
    return {
        "number": 7,
        "title": "docs: x",
        "head": {"ref": "claude/x", "sha": SHA, "repo": {"full_name": "O/R"}},
        "user": {"login": "agent[bot]"},
        "labels": [{"name": "fix-round-1"}, {"name": "fix-round-2"}],
        "auto_merge": None,
        "draft": True,
        "mergeable": None,
        "changed_files": 1,
        "created_at": "2026-12-24T18:40:00Z",
        "updated_at": "2026-12-24T18:50:00Z",
        **kw,
    }


def check(number: int, name: str, conclusion: str | None) -> dict[str, Any]:
    status = "completed" if conclusion else "in_progress"
    return {"id": number, "name": name, "status": status, "conclusion": conclusion}


def status(context: str, state: str, description: str = "") -> dict[str, Any]:
    return {
        "context": context,
        "state": state,
        "description": description,
        "created_at": "2026-12-24T18:52:00Z",
        "creator": {"login": sources.BOT},
    }


def commit(author: str, by: str, time: str) -> dict[str, Any]:
    return {
        "event": "committed",
        "author": {"name": author},
        "committer": {"name": by, "date": time},
    }


def routes(**changed: Any) -> dict[str, Any]:
    checks = [check(2, "lint", None), check(1, "lint", "failure"), check(3, "e2e", "cancelled")]
    return {
        "rules/branches/main": RULESET,
        "pulls?state=open&base=main": [pr()],
        "pulls/7": pr(),
        "pulls/7/files": [{"filename": "docs/x.md", "status": "modified"}],
        "pulls/7/reviews": [],
        "issues/7/timeline": [
            commit(sources.BOT, "Claude", "2026-12-24T18:41:00Z"),
            {"event": "labeled", "created_at": "2026-12-24T18:45:00Z"},
            {"event": "reviewed", "submitted_at": "2026-12-24T18:44:00Z"},
            commit(sources.BOT, "GitHub", "2026-12-24T18:50:00Z"),
            {"event": "cross-referenced"},
        ],
        f"commits/{SHA}/statuses": [
            status("agent-run", "pending", "start review, attempt 2"),
            status("agent-run", "pending", "start review, attempt 1"),
            status("qa", "failure"),
        ],
        f"commits/{SHA}/check-runs?filter=latest&per_page=100": {
            "total_count": 3,
            "check_runs": checks,
        },
        f"compare/main...{SHA}": {"behind_by": 1},
        "pulls?state=all&head=o:agent/dro-9": [],
        "pulls?state=all&sort=updated&direction=desc&per_page=100": [],
        **changed,
    }


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The API as a dict; a test changes an answer by changing the dict."""
    answers = routes()
    monkeypatch.setattr(time, "sleep", lambda _: None)

    def answer(_: GitHub, path: str) -> Any:
        if isinstance(answers[path], Exception):
            raise answers[path]
        return answers[path]

    monkeypatch.setattr(GitHub, "get", answer)
    monkeypatch.setattr(GitHub, "get_all", answer)
    return answers


GH = GitHub("o/r", "t")
RULES = Rules(
    policy=Policy.load(ROOT / "policy" / "tiers.yml"),
    required_checks=frozenset({"lint"}),
    code_owners=frozenset(),
    linear_key="",
    paused=False,
)


@pytest.mark.usefixtures("github")
def test_a_pull_request_is_read_whole() -> None:
    state = pull_state(GH, RULES, 7)
    assert state.tier is Tier.LOW
    assert state.updated_at == datetime(2026, 12, 24, 18, 50, tzinfo=UTC)
    assert state.quiet_since == datetime(2026, 12, 24, 18, 45, tzinfo=UTC)  # not the bot's update
    assert state.checks == {"lint": Check.RUNNING, "e2e": Check.RED}
    assert (state.failed_reviews, state.missing_reviews) == (("qa",), ("ai-review",))
    assert state.fix_rounds == 2
    assert state.mergeable is None
    assert state.behind
    assert state.run == Run(Action.START_REVIEW, 2, datetime(2026, 12, 24, 18, 52, tzinfo=UTC))


def test_a_conflict_is_asked_about_until_github_knows(
    github: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 2:
            github["pulls/7"]["mergeable"] = False

    monkeypatch.setattr(time, "sleep", pause)
    assert pull_state(GH, RULES, 7).mergeable is False
    assert len(pauses) == 2


def test_a_cut_off_list_of_checks_is_an_error(github: dict[str, Any]) -> None:
    github[f"commits/{SHA}/check-runs?filter=latest&per_page=100"]["total_count"] = 101
    with pytest.raises(SourceError, match="more than 100"):
        pull_state(GH, RULES, 7)


def test_required_checks_come_from_the_ruleset(github: dict[str, Any]) -> None:
    assert required_checks(GH) == frozenset({"lint"})
    github["rules/branches/main"] = []
    with pytest.raises(SourceError, match="requires no CI"):
        required_checks(GH)


def test_forks_and_dependabot_are_left_alone() -> None:
    assert not_ours(pr(), "o/r") is None
    assert not_ours(pr(head={"repo": None}), "o/r")
    assert not_ours(pr(head={"repo": {"full_name": "someone/r"}}), "o/r")
    assert not_ours(pr(user={"login": "dependabot[bot]"}), "o/r")


def linear(
    labels: list[str], issue_labels: tuple[str, ...] = ("needs-human",), blocker: str = "started"
) -> dict[str, Any]:
    blockers = [("blocks", "DRO-1", "completed"), ("blocks", "DRO-2", blocker)]
    relations = [
        {"type": kind, "issue": {"identifier": name, "state": {"type": state}}}
        for kind, name, state in [*blockers, ("related", "DRO-3", "started")]
    ]
    issue = {
        "number": 9,
        "title": "Fix the thing",
        "priority": 2,
        "labels": {"nodes": [{"name": name} for name in ("agent-cloud", *issue_labels)]},
        "inverseRelations": {"nodes": relations},
    }
    project = {"labels": {"nodes": [{"name": name} for name in labels]}}
    return {
        "data": {
            "projects": {"nodes": [project]},
            "ready": {"nodes": [issue]},
        }
    }


def test_the_queue(github: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "_request", lambda *a: linear([]))
    found = queue(GH, "P", "key", paused=False)
    issue = Issue(9, 2, needs_human=True, open_blockers=("DRO-2",), title="Fix the thing")
    assert found.ready == (issue,)
    assert not found.paused
    github["pulls?state=all&head=o:agent/dro-9"] = [pr(state="closed")]
    assert queue(GH, "P", "key", paused=False).ready[0].tried
    monkeypatch.setattr(sources, "_request", lambda *a: linear([], ("agent-ready",)))
    assert queue(GH, "P", "key", paused=False).ready == ()  # the local conveyor may take it
    monkeypatch.setattr(sources, "_request", lambda *a: linear(["agents-paused"]))
    assert queue(GH, "P", "key", paused=False).paused


def test_a_queue_that_cannot_be_read_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[dict[str, Any]] = [
        {"errors": ["no"]},
        {"data": {"projects": {"nodes": []}}},
    ]
    for answer in answers:
        monkeypatch.setattr(sources, "_request", lambda *a, answer=answer: answer)
        with pytest.raises(SourceError, match="Linear"):
            queue(GH, "P", "key", paused=False)


@pytest.fixture
def summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    page = tmp_path / "summary.md"
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_STEP_SUMMARY": str(page)}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sources, "_request", lambda *a: linear([]))
    return page


def test_one_unreadable_pull_request_does_not_hide_the_rest(
    github: dict[str, Any],
    summary: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("AGENTS_PAUSED", "false")
    github["pulls?state=open&base=main"] = [pr(number=6), pr()]
    github["pulls/6"] = SourceError("boom | x")
    assert cli.main() == 1
    printed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(p["subject"], p["step"]) for p in printed] == [
        ("PR #6", "cannot read"),
        ("PR #7", "wait"),
        ("queue", "wait"),
    ]
    assert "| PR #6 | cannot read | boom / x | failed |" in summary.read_text()


@pytest.mark.usefixtures("github", "summary")
def test_an_unset_kill_switch_means_paused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENTS_PAUSED", raising=False)
    assert cli.main() == 0
    assert capsys.readouterr().out.count("agents are paused") == 2


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The `gh` commands the controller ran; none of them reaches GitHub."""
    commands: list[list[str]] = []

    def run(command: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert kw["env"].items() >= {("GH_TOKEN", "bot")}
        commands.append(command)
        broken = "update-branch" in " ".join(command)
        return subprocess.CompletedProcess(command, int(broken), "", "no such commit")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("AGENTS_PAUSED", "false")
    monkeypatch.setenv("BOT_TOKEN", "bot")
    return commands


def green(github: dict[str, Any], **changed: Any) -> None:
    """PR #7 as a green draft that is up to date."""
    github["pulls/7"] = pr(mergeable=True, labels=[], **changed)
    github[f"compare/main...{SHA}"] = {"behind_by": 0}
    github[f"commits/{SHA}/statuses"] = [status("ai-review", "success")]
    github[f"commits/{SHA}/check-runs?filter=latest&per_page=100"] = {
        "total_count": 1,
        "check_runs": [check(1, "lint", "success")],
    }


@pytest.mark.usefixtures("summary")
def test_it_takes_its_own_steps(github: dict[str, Any], ran: list[list[str]]) -> None:
    green(github)
    assert cli.main() == 0
    green(github, draft=False)
    assert cli.main() == 0
    assert ran == [
        ["gh", "pr", "ready", "--repo", "o/r", "7"],
        [
            *["gh", "pr", "merge", "--auto", "--squash", "--match-head-commit"],
            SHA,
            "--repo",
            "o/r",
            "7",
        ],
    ]


@pytest.mark.usefixtures("summary")
def test_a_failed_step_is_red_and_ends_with_a_human(
    github: dict[str, Any], ran: list[list[str]]
) -> None:
    green(github, created_at=datetime.now(UTC).isoformat())
    github[f"compare/main...{SHA}"] = {"behind_by": 1}
    github["issues/7/timeline"] = []
    assert cli.main() == 1
    assert [c[4] for c in ran] == ["repos/o/r/pulls/7/update-branch"]
    ran.clear()
    github["pulls/7"]["created_at"] = "2020-01-01T00:00:00Z"
    assert cli.main() == 1
    assert [c[2] for c in ran[1:]] == ["repos/o/r/issues/7/labels", "repos/o/r/issues/7/comments"]


@pytest.mark.usefixtures("summary")
@pytest.mark.parametrize("stop", ["switch", "label", "linear", "no token"])
def test_a_stop_stops_everything(
    stop: str, github: dict[str, Any], ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    green(github)
    if stop == "switch":
        monkeypatch.setenv("AGENTS_PAUSED", "true")
    elif stop == "no token":
        monkeypatch.delenv("BOT_TOKEN")
    else:
        answer = linear(["agents-paused"]) if stop == "label" else {"errors": ["no"]}
        monkeypatch.setattr(sources, "_request", lambda *a: answer)
    cli.main()
    assert ran == []


def test_a_hanging_command_does_not_stop_the_others(
    github: dict[str, Any],
    ran: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def hang(command: list[str], **_: Any) -> None:
        ran.append(command)
        raise subprocess.TimeoutExpired(command, 60)

    green(github)
    github["pulls?state=open&base=main"] = [pr(), pr()]
    monkeypatch.setattr(subprocess, "run", hang)
    monkeypatch.setattr(sources, "_request", lambda *a: linear([]))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert cli.main() == 1
    assert capsys.readouterr().out.count('"reason": "TimeoutExpired"') == 2


AGENT_PR = {
    "title": "chore: x [DRO-9]",
    "user": {"login": sources.BOT},
    "head": {"ref": "agent/dro-9", "sha": SHA, "repo": {"full_name": "o/r"}},
}


@pytest.fixture
def fired(
    github: dict[str, Any], summary: Path, ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> list[str]:
    """The starts that were sent, with an empty pull request of the controller waiting."""
    started: list[str] = []
    green(github, changed_files=0, **AGENT_PR)
    github["pulls?state=open&base=main"] = [github["pulls/7"]]
    monkeypatch.setattr(sessions, "fire", lambda routine, token: started.append(routine))
    monkeypatch.setenv("AGENT_FIRE_TOKEN", "secret")
    monkeypatch.setenv("AGENT_ROUTINE_ID", "trig_1")
    facts = gate_sources.collect(GH, pr(labels=[]), frozenset(), "", False)
    monkeypatch.setattr(sources, "collect", lambda *a: facts)

    answer = {"data": {**linear([])["data"], "issue": {"state": {"type": "started"}}}}
    monkeypatch.setattr(sources, "_request", lambda *a: answer)
    return started


def test_an_author_is_recorded_and_then_started(fired: list[str], ran: list[list[str]]) -> None:
    assert cli.main() == 0
    assert [c[2] for c in ran] == [f"repos/o/r/statuses/{SHA}"]
    assert "-fstate=pending" in ran[0]
    assert ran[0][-1].startswith("-fdescription=start author, attempt 1: the issue has no code")
    assert fired == ["trig_1"]


def test_only_the_controllers_own_pull_requests_get_agents(
    fired: list[str],
    github: dict[str, Any],
    ran: list[list[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = datetime.now(UTC).isoformat()
    github["pulls/7"] |= {"user": {"login": "someone"}, "changed_files": 1, "created_at": now}
    github["issues/7/timeline"] = []
    github[f"commits/{SHA}/check-runs?filter=latest&per_page=100"]["check_runs"] = [
        check(1, "lint", "failure")
    ]
    cli.main()
    assert '"step": "start repair"' in capsys.readouterr().out
    assert (fired, ran) == ([], [])


def test_without_the_token_nothing_starts(
    fired: list[str], ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENT_FIRE_TOKEN")
    cli.main()
    assert (fired, ran) == ([], [])


def test_the_daily_cap_holds(
    fired: list[str], github: dict[str, Any], ran: list[list[str]]
) -> None:
    now = datetime.now(UTC).isoformat()
    start = status("agent-run", "pending", "start review, attempt 1") | {"created_at": now}
    refused = start | {"state": "error"}
    old = start | {"created_at": "2020-01-01T00:00:00Z"}
    page = "pulls?state=all&sort=updated&direction=desc&per_page=100"
    github[page] = [pr(**AGENT_PR | {"updated_at": now}), pr(updated_at=now)]
    github["pulls/7/commits"] = [{"sha": "earlier"}]
    github["commits/earlier/statuses"] = [start] * cli.STARTS_PER_DAY + [refused, old]
    assert sources.recent_starts(GH, datetime.now(UTC)) == cli.STARTS_PER_DAY - 1
    github["commits/earlier/statuses"].append(start)
    assert cli.main() == 0
    assert (fired, ran) == ([], [])


@pytest.mark.usefixtures("fired")
def test_a_refused_start_is_recorded_as_refused(
    ran: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any) -> None:
        raise sessions.RefusedError("the session was not started: HTTP 429")

    monkeypatch.setattr(sessions, "fire", refuse)
    assert cli.main() == 1
    assert [c[4] for c in ran[:2]] == ["-fstate=pending", "-fstate=error"]
    assert ran[1][5].startswith("-fdescription=refused start author, attempt 1: ")


@pytest.mark.parametrize(
    ("error", "refused"),
    [
        (urllib.error.HTTPError("", 429, "", Message(), None), True),
        (urllib.error.HTTPError("", 503, "", Message(), None), True),
        (urllib.error.HTTPError("", 500, "", Message(), None), False),
        (TimeoutError(), False),
        (IncompleteRead(b""), False),
    ],
)
def test_only_a_certain_refusal_counts_as_one(
    error: Exception, refused: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: Any, **__: Any) -> None:
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(actions.ActionError) as caught:
        sessions.fire("trig_1", "secret")
    assert isinstance(caught.value, sessions.RefusedError) is refused
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (
            b'{"error": {"type": "invalid_request_error", "message": "it is paused"}}',
            "it is paused",
        ),
        (b"<html>", "no reason given"),
        (b"[]", "no reason given"),
    ],
)
def test_a_refusal_says_why(body: bytes, reason: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise urllib.error.HTTPError("", 400, "", Message(), io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(sessions.RefusedError, match=f"HTTP 400, {reason}"):
        sessions.fire("trig_1", "secret")


def test_a_token_that_cannot_be_sent_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[urllib.request.Request] = []

    def send(request: urllib.request.Request, **_: Any) -> io.BytesIO:
        sent.append(request)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", send)
    sessions.fire("trig_1", " secret\n")
    assert sent[0].get_header("Authorization") == "Bearer secret"
    assert sent[0].data == b"{}"  # the API refuses a start with text
    with pytest.raises(sessions.RefusedError) as caught:
        sessions.fire("trig_1", "sec\nret")
    assert "ret" not in str(caught.value)
    assert len(sent) == 1


def test_a_refused_start_is_read_back(github: dict[str, Any]) -> None:
    text = "start author, attempt 2"
    first = status("agent-run", "pending", text) | {"created_at": "2026-12-24T18:00:00Z"}
    github[f"commits/{SHA}/statuses"] = [
        status("agent-run", "error", f"refused {text}"),
        status("agent-run", "pending", text),
        first | {"state": "error", "description": f"refused {text}"},
        first,
        first | {"description": "start author, attempt 1", "created_at": "2026-12-24T16:00:00Z"},
    ]
    run = pull_state(GH, RULES, 7).run
    assert run is not None
    assert (run.action, run.attempt) == (Action.START_AUTHOR, 1)
    assert run.refused_since == datetime(2026, 12, 24, 18, 0, tzinfo=UTC)


def test_the_next_issue_becomes_a_draft_pull_request(
    fired: list[str], github: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command[2:])
        out = "main1\ntree1" if "commits/main" in command[2] else "new1"
        exists = "git/refs" in command[2]  # a run that stopped half-way left the branch
        return subprocess.CompletedProcess(command, int(exists), out, "Reference already exists")

    monkeypatch.setattr(subprocess, "run", run)
    free = linear([], issue_labels=(), blocker="completed")
    free["data"]["issue"] = {"state": {"type": "started"}, "title": "x"}
    monkeypatch.setattr(sources, "_request", lambda *a: free)
    assert cli.main() == 0
    assert [c[0] for c in calls] == [f"repos/o/r/statuses/{SHA}"]  # PR #7 is under way
    calls.clear()
    github["pulls?state=open&base=main"] = []
    assert cli.main() == 0
    assert [c[0].removeprefix("repos/o/r/") for c in calls] == [
        "commits/main",
        "git/commits",
        "git/refs",
        "pulls",
    ]
    assert {"-Fdraft=true", "-fhead=agent/dro-9"} < set(calls[-1])
    assert "-ftitle=chore: Fix the thing [DRO-9]" in calls[-1]
    assert len(fired) == 1


@pytest.mark.usefixtures("fired")
def test_a_pull_request_that_merges_meanwhile_makes_room_for_the_next_issue(
    github: dict[str, Any],
    ran: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    free = linear([], issue_labels=(), blocker="completed")
    free["data"]["issue"] = {"state": {"type": "started"}}
    monkeypatch.setattr(sources, "_request", lambda *a: free)
    monkeypatch.setattr(cli, "open_pull", lambda issue, *_: ran.append([str(issue.number)]))
    green(github, state="open", **AGENT_PR)
    github["pulls?state=open&base=main"] = [github["pulls/7"]]
    github[f"compare/main...{SHA}"] = {"behind_by": 1}
    assert cli.main() == 1  # the branch cannot be updated
    assert ["9"] not in ran
    ran.clear()
    capsys.readouterr()
    github["pulls/7"] = github["pulls/7"] | {"state": "closed"}
    assert cli.main() == 0
    assert '"step": "finished"' in capsys.readouterr().out
    assert [c[-1] for c in ran[1:]] == ["9"]  # and nobody was called


def test_only_the_bot_can_record_a_run(github: dict[str, Any]) -> None:
    forged = status("agent-run", "pending", "start review, attempt 2") | {
        "creator": {"login": "someone"}
    }
    github[f"commits/{SHA}/statuses"] = [
        forged,
        status("agent-run", "success", "start review, attempt 1"),
    ]
    run = pull_state(GH, RULES, 7).run
    assert run is not None
    assert (run.attempt, run.ended) == (1, True)


def test_a_closed_issue_is_seen(github: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    github["pulls/7"] = pr(title="docs: x [DRO-28]")
    facts = gate_sources.collect(GH, pr(), frozenset(), "", False)
    monkeypatch.setattr(sources, "collect", lambda *a: facts)
    for kind, closed in (("completed", True), ("started", False)):
        answer = {"data": {"issue": {"state": {"type": kind}}}}
        monkeypatch.setattr(sources, "_request", lambda *a, answer=answer: answer)
        assert pull_state(GH, RULES, 7).issue_closed is closed


def test_an_answer_that_is_not_json_is_a_source_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(b"<html>"))
    with pytest.raises(SourceError):
        GitHub("o/r", "t").get("pulls/7")
