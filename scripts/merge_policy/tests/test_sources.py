"""Fact collection: issue reference, CODEOWNERS, reviews, statuses and Linear labels."""

import urllib.request
from pathlib import Path
from typing import Any

import pytest

from merge_policy import sources
from merge_policy.sources import (
    GitHub,
    SourceError,
    approvers,
    code_owners,
    collect,
    issue_ref,
    latest_statuses,
    linear_labels,
)

SHA = "abc123"


class FakeGitHub(GitHub):
    def __init__(self, routes: dict[str, Any]) -> None:
        super().__init__("o/r", "t")
        self.routes = routes

    def get_all(self, path: str) -> list[Any]:
        result: list[Any] = self.routes[path]
        return result


def pr(title: str = "feat(api): x [DRO-42]", ref: str = "claude/x", **kw: Any) -> dict[str, Any]:
    return {
        "number": 7,
        "title": title,
        "head": {"ref": ref, "sha": SHA},
        "user": {"login": "Agent"},
        "labels": [],
        "auto_merge": None,
        **kw,
    }


def test_issue_ref() -> None:
    assert issue_ref(pr()) == "DRO-42"
    assert issue_ref(pr(title="chore: bump", ref="dro-9-hooks")) == "DRO-9"
    assert issue_ref(pr(title="chore(api): bump deps", ref="dependabot/uv/x")) is None


def test_code_owners_skips_teams(tmp_path: Path) -> None:
    f = tmp_path / "CODEOWNERS"
    f.write_text("# x @nobody\n/.claude/ @Ivan @org/team\n/Makefile @ivan  # tail @x\n")
    assert code_owners(f) == frozenset({"ivan"})


def test_approvers_take_the_latest_review_on_head() -> None:
    gh = FakeGitHub(
        {
            "pulls/7/reviews": [
                {"state": "APPROVED", "user": {"login": "A"}, "commit_id": SHA},
                {"state": "COMMENTED", "user": {"login": "A"}, "commit_id": SHA},
                {"state": "APPROVED", "user": {"login": "B"}, "commit_id": SHA},
                {"state": "CHANGES_REQUESTED", "user": {"login": "B"}, "commit_id": SHA},
                {"state": "APPROVED", "user": {"login": "C"}, "commit_id": "old"},
            ]
        }
    )
    assert approvers(gh, 7, SHA) == frozenset({"a"})


def test_latest_status_per_context_wins() -> None:
    gh = FakeGitHub(
        {
            f"commits/{SHA}/statuses": [
                {"context": "qa", "state": "success", "creator": {"login": "q"}},
                {"context": "qa", "state": "failure", "creator": {"login": "q"}},
            ]
        }
    )
    assert latest_statuses(gh, SHA)["qa"].state == "success"


def test_untrusted_newer_status_does_not_hide_the_trusted_one() -> None:
    """DRO-90: filter by creator before picking the newest, or a forged newer status hides
    the bot's verdict."""
    gh = FakeGitHub(
        {
            f"commits/{SHA}/statuses": [
                {"context": "qa", "state": "success", "creator": {"login": "github-actions[bot]"}},
                {"context": "qa", "state": "failure", "creator": {"login": "bot"}},
            ]
        }
    )
    assert latest_statuses(gh, SHA, frozenset({"bot"}))["qa"].state == "failure"
    assert latest_statuses(gh, SHA)["qa"].state == "success"


def test_linear_needs_an_api_key() -> None:
    with pytest.raises(SourceError, match="LINEAR_API_KEY"):
        linear_labels("DRO-1", "")


def test_linear_risk_group_labels_are_prefixed(monkeypatch: pytest.MonkeyPatch) -> None:
    nodes = [
        {"name": "High", "parent": {"name": "risk"}},
        {"name": "fix-round-2", "parent": {"name": "agent"}},
        {"name": "infra", "parent": None},
    ]
    payload = {"data": {"issue": {"labels": {"nodes": nodes}}}}
    monkeypatch.setattr(sources, "_request", lambda *a, **k: payload)
    assert linear_labels("DRO-1", "key") == frozenset({"risk:high", "fix-round-2", "infra"})


def test_linear_missing_issue_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "_request", lambda *a, **k: {"data": {"issue": None}})
    with pytest.raises(SourceError, match="not found"):
        linear_labels("DRO-1", "key")


def test_collect(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = FakeGitHub(
        {
            "pulls/7/files": [
                {"filename": "a.md", "status": "renamed", "previous_filename": "CLAUDE.md"}
            ],
            f"commits/{SHA}/statuses": [],
            "pulls/7/reviews": [],
        }
    )
    monkeypatch.setattr(sources, "linear_labels", lambda issue, key: frozenset({"risk:medium"}))
    facts = collect(
        gh,
        pr(labels=[{"name": "Fix-Round-1"}], auto_merge={"merge_method": "squash"}),
        frozenset({"ivan"}),
        "key",
        paused=True,
    )
    assert facts.files[0].previous_path == "CLAUDE.md"
    assert facts.labels == frozenset({"fix-round-1", "risk:medium"})
    assert facts.author == "agent"
    assert facts.auto_merge_enabled
    assert facts.agents_paused


def test_only_https_is_requested() -> None:
    with pytest.raises(SourceError, match="non-HTTPS"):
        sources._request("file:///etc/passwd", "t")


def test_linear_request_asks_for_plain_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linear rejects GitHub's media type with HTTP 406."""
    seen: dict[str, str] = {}

    class Resp:
        def __enter__(self) -> "Resp":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self, *a: object) -> bytes:
            return b"{}"

    def fake_urlopen(req: Any, timeout: int) -> Resp:
        seen.update({k.lower(): v for k, v in req.header_items()})
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    sources._request(sources.LINEAR_API, "", {"query": "{}"}, "lin_key")
    assert seen["accept"] == "application/json"
    assert seen["authorization"] == "lin_key"
    sources._request("https://api.github.com/x", "tok")
    assert seen["accept"] == "application/vnd.github+json"
    assert seen["authorization"] == "Bearer tok"
