"""What the controller reads from GitHub and Linear, and what it prints."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from merge_policy.controller import __main__ as cli
from merge_policy.controller import sources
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
        "creator": {"login": "bot"},
    }


def routes(**changed: Any) -> dict[str, Any]:
    checks = [check(2, "lint", None), check(1, "lint", "failure"), check(3, "e2e", "cancelled")]
    return {
        "rules/branches/main": RULESET,
        "pulls?state=open&base=main": [pr()],
        "pulls/7": pr(),
        "pulls/7/files": [{"filename": "docs/x.md", "status": "modified"}],
        "pulls/7/reviews": [],
        f"commits/{SHA}": {"commit": {"committer": {"date": "2026-12-24T18:48:32Z"}}},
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
        **changed,
    }


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The API as a dict; a test changes an answer by changing the dict."""
    answers = routes()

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
    assert state.head_at == datetime(2026, 12, 24, 18, 48, 32, tzinfo=UTC)
    assert state.checks == {"lint": Check.RUNNING, "e2e": Check.RED}
    assert (state.failed_reviews, state.missing_reviews) == (("qa",), ("ai-review",))
    assert state.fix_rounds == 2
    assert state.mergeable is None
    assert state.behind
    assert state.run == Run(Action.START_REVIEW, 2, datetime(2026, 12, 24, 18, 52, tzinfo=UTC))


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


def linear(labels: list[str]) -> dict[str, Any]:
    blockers = [("blocks", "DRO-1", "completed"), ("blocks", "DRO-2", "started")]
    relations = [
        {"type": kind, "issue": {"identifier": name, "state": {"type": state}}}
        for kind, name, state in [*blockers, ("related", "DRO-3", "started")]
    ]
    issue = {
        "number": 9,
        "priority": 2,
        "labels": {"nodes": [{"name": "agent-ready"}, {"name": "needs-human"}]},
        "inverseRelations": {"nodes": relations},
    }
    project = {"labels": {"nodes": [{"name": name} for name in labels]}}
    return {
        "data": {
            "projects": {"nodes": [project]},
            "active": {"nodes": [{"number": 1}]},
            "ready": {"nodes": [issue]},
        }
    }


def test_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "_request", lambda *a: linear([]))
    found = queue("P", "key", paused=False)
    assert found.ready == (Issue(9, 2, needs_human=True, open_blockers=("DRO-2",)),)
    assert (found.in_progress, found.paused) == (1, False)
    monkeypatch.setattr(sources, "_request", lambda *a: linear(["agents-paused"]))
    assert queue("P", "key", paused=False).paused


def test_a_queue_that_cannot_be_read_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    answers: list[dict[str, Any]] = [
        {"errors": ["no"]},
        {"data": {"projects": {"nodes": []}}},
    ]
    for answer in answers:
        monkeypatch.setattr(sources, "_request", lambda *a, answer=answer: answer)
        with pytest.raises(SourceError, match="not read"):
            queue("P", "key", paused=False)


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
    assert [(p["subject"], p["would"]) for p in printed] == [
        ("PR #6", "cannot read"),
        ("PR #7", "wait"),
        ("queue", "wait"),
    ]
    assert "| PR #6 | cannot read | boom / x |" in summary.read_text()


@pytest.mark.usefixtures("github", "summary")
def test_an_unset_kill_switch_means_paused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENTS_PAUSED", raising=False)
    assert cli.main() == 0
    assert capsys.readouterr().out.count("agents are paused") == 2


def test_nothing_here_can_write() -> None:
    """Shadow mode: the only request with a body is the read query to Linear."""
    code = "".join(p.read_text() for p in (ROOT / "scripts/merge_policy/controller").glob("*.py"))
    assert ".post" not in code
    assert "mutation" not in code
