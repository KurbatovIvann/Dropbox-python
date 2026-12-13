"""When the preview trigger starts a Vercel preview, and how it talks to the APIs (DRO-50)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from deploy import vercel_preview as vp
from deploy.vercel_preview import ApiError, Vercel

ROOT = Path(__file__).resolve().parents[3]
SHA = "a" * 40
ENV = {
    "GITHUB_REPOSITORY": "Owner/repo",
    "HEAD_BRANCH": "claude/x",
    "HEAD_SHA": SHA,
    "REPO_ID": "123",
}
PULLS = "repos/Owner/repo/pulls?state=open&base=main&head=Owner%3Aclaude%2Fx&per_page=100"


def pr(draft: bool = False, labels: tuple[str, ...] = (), **kw: Any) -> dict[str, Any]:
    return {
        "number": 7,
        "state": "open",
        "draft": draft,
        "labels": [{"name": n} for n in labels],
        "head": {"ref": "claude/x", "sha": SHA},
        **kw,
    }


def getter(routes: dict[str, Any]) -> vp.Getter:
    def get(path: str) -> Any:
        value = routes[path]
        if isinstance(value, Exception):
            raise value
        return value

    return get


class FakeVercel(Vercel):
    def __init__(self, deployments: list[dict[str, Any]] | None = None) -> None:
        super().__init__("t", "team", "prj")
        self.existing = deployments or []
        self.created: list[tuple[str, str, str]] = []

    def deployments_for(self, sha: str) -> list[dict[str, Any]]:
        assert sha == SHA
        return self.existing

    def deploy(self, repo_id: str, branch: str, sha: str) -> dict[str, Any]:
        self.created.append((repo_id, branch, sha))
        return {"url": "dbx-new.vercel.app"}


# ---------------------------------------------------------------- the rule


@pytest.mark.parametrize(
    ("pull", "expected"),
    [
        (pr(), True),
        (pr(draft=True), False),
        (pr(draft=True, labels=("preview",)), True),
        (pr(draft=True, labels=("risk:critical",)), False),
        (pr(state="closed"), False),
        (pr(state="closed", labels=("preview",)), False),
        # Without a draft field the PR counts as a draft: never build by accident.
        ({"state": "open", "labels": []}, False),
        ({"state": "open", "labels": None, "draft": True}, False),
        ({"state": "open", "labels": ["preview"], "draft": True}, False),
    ],
)
def test_wants_preview(pull: dict[str, Any], expected: bool) -> None:
    assert vp.wants_preview(pull) is expected


# ---------------------------------------------------------------- trigger


def test_ready_pr_without_a_preview_gets_one() -> None:
    # A CANCELED deployment (e.g. from before DRO-50) is not a preview.
    vercel = FakeVercel([{"state": "CANCELED", "url": "old.vercel.app"}])
    summary = vp.trigger(ENV, getter({PULLS: [pr()]}), vercel)
    assert vercel.created == [("123", "claude/x", SHA)]
    assert "dbx-new.vercel.app" in summary
    assert "#7" in summary


@pytest.mark.parametrize("state", ["QUEUED", "INITIALIZING", "BUILDING", "READY"])
def test_commit_with_a_live_preview_is_not_rebuilt(state: str) -> None:
    vercel = FakeVercel([{"state": state, "url": "live.vercel.app"}])
    summary = vp.trigger(ENV, getter({PULLS: [pr()]}), vercel)
    assert vercel.created == []
    assert "live.vercel.app" in summary


def test_ready_state_is_read_when_state_is_absent() -> None:
    vercel = FakeVercel([{"readyState": "READY", "url": "live.vercel.app"}])
    vp.trigger(ENV, getter({PULLS: [pr()]}), vercel)
    assert vercel.created == []


@pytest.mark.parametrize("state", ["ERROR", "CANCELED", "DELETED", ""])
def test_failed_or_cancelled_deployments_are_rebuilt(state: str) -> None:
    vercel = FakeVercel([{"state": state}])
    vp.trigger(ENV, getter({PULLS: [pr()]}), vercel)
    assert len(vercel.created) == 1


def test_draft_pr_gets_no_preview() -> None:
    vercel = FakeVercel()
    summary = vp.trigger(ENV, getter({PULLS: [pr(draft=True)]}), vercel)
    assert vercel.created == []
    assert "no preview" in summary


def test_draft_pr_labelled_preview_gets_one() -> None:
    vercel = FakeVercel()
    vp.trigger(ENV, getter({PULLS: [pr(draft=True, labels=("preview",))]}), vercel)
    assert len(vercel.created) == 1


def test_branch_without_open_pr_gets_no_preview() -> None:
    vercel = FakeVercel()
    vp.trigger(ENV, getter({PULLS: []}), vercel)
    assert vercel.created == []


def test_any_qualifying_pr_of_the_branch_counts() -> None:
    vercel = FakeVercel()
    prs = [pr(draft=True, number=1), pr(number=2)]
    summary = vp.trigger(ENV, getter({PULLS: prs}), vercel)
    assert len(vercel.created) == 1
    assert "#2" in summary


def test_moved_branch_is_left_to_the_newer_run() -> None:
    vercel = FakeVercel()
    moved = pr(head={"ref": "claude/x", "sha": "b" * 40})
    summary = vp.trigger(ENV, getter({PULLS: [moved]}), vercel)
    assert vercel.created == []
    assert "moved" in summary


def test_missing_token_fails_when_a_preview_is_due() -> None:
    with pytest.raises(ApiError, match="VERCEL_TOKEN"):
        vp.trigger(ENV, getter({PULLS: [pr()]}), None)


def test_missing_token_is_fine_when_nothing_is_due() -> None:
    assert "no preview" in vp.trigger(ENV, getter({PULLS: [pr(draft=True)]}), None)


def test_github_errors_propagate() -> None:
    with pytest.raises(ApiError):
        vp.trigger(ENV, getter({PULLS: ApiError("HTTP 500")}), FakeVercel())


def test_unexpected_pr_payload_is_an_error() -> None:
    with pytest.raises(ApiError):
        vp.trigger(ENV, getter({PULLS: {"message": "rate limited"}}), FakeVercel())


# ---------------------------------------------------------------- HTTP clients


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def test_http_json_refuses_plain_http() -> None:
    with pytest.raises(ApiError):
        vp.http_json("http://api.github.com/x")


def test_http_json_posts_json_and_decodes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[urllib.request.Request] = []

    def fake_open(req: urllib.request.Request, timeout: float) -> FakeResponse:
        seen.append(req)
        return FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    result = vp.http_json("https://api.vercel.com/x", {"Authorization": "Bearer t"}, {"a": 1})
    assert result == {"ok": True}
    assert seen[0].get_method() == "POST"
    assert seen[0].data == b'{"a": 1}'
    assert seen[0].get_header("Authorization") == "Bearer t"


def test_http_errors_hide_the_query_string(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_open(req: urllib.request.Request, timeout: float) -> FakeResponse:
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    with pytest.raises(ApiError, match="HTTP 403") as info:
        vp.http_json("https://api.vercel.com/v7/deployments?teamId=team_1")
    assert "team_1" not in str(info.value)


def test_network_and_json_errors_become_api_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: FakeResponse(b"<html>"))
    with pytest.raises(ApiError):
        vp.http_json("https://api.github.com/x")


def test_vercel_client_urls_and_body(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any]] = []

    def fake_http(url: str, headers: Any = None, body: Any = None) -> Any:
        calls.append((url, body))
        return {"deployments": [{"state": "READY"}, "junk"]} if body is None else {"url": "u"}

    monkeypatch.setattr(vp, "http_json", fake_http)
    client = Vercel("t", "team_1", "prj_1")
    assert client.deployments_for(SHA) == [{"state": "READY"}]
    assert client.deploy("123", "claude/x", SHA) == {"url": "u"}
    (list_url, _), (create_url, body) = calls
    assert list_url.startswith("https://api.vercel.com/v7/deployments?teamId=team_1")
    assert f"sha={SHA}" in list_url
    assert "projectId=prj_1" in list_url
    assert create_url == "https://api.vercel.com/v13/deployments?teamId=team_1"
    assert body == {
        "name": "prj_1",
        "project": "prj_1",
        "gitSource": {"type": "github", "repoId": "123", "ref": "claude/x", "sha": SHA},
    }
    assert "target" not in body  # previews only, never production


@pytest.mark.parametrize("payload", [{"error": "x"}, [], None])
def test_vercel_list_must_be_a_list(monkeypatch: pytest.MonkeyPatch, payload: Any) -> None:
    monkeypatch.setattr(vp, "http_json", lambda *a, **k: payload)
    with pytest.raises(ApiError):
        Vercel("t", "team", "prj").deployments_for(SHA)


def test_vercel_deploy_must_return_an_object(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vp, "http_json", lambda *a, **k: [])
    with pytest.raises(ApiError):
        Vercel("t", "team", "prj").deploy("1", "b", SHA)


def test_github_getter_authenticates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(vp, "http_json", lambda url, headers=None: seen.append((url, headers)))
    vp.github_getter("tok")("repos/o/r/pulls")
    assert seen == [
        (
            "https://api.github.com/repos/o/r/pulls",
            {
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer tok",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
    ]


# ---------------------------------------------------------------- CLI and config


def _cli_env(monkeypatch: pytest.MonkeyPatch, vercel_token: str) -> None:
    env = {**ENV, "GITHUB_TOKEN": "g", "VERCEL_TOKEN": vercel_token}
    env |= {"VERCEL_ORG_ID": "team_1", "VERCEL_PROJECT_ID": "prj_1"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_cli_starts_a_preview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(monkeypatch, "vt")

    def fake_http(url: str, headers: Any = None, body: Any = None) -> Any:
        if url.startswith(vp.GITHUB_API):
            return [pr()]
        return {"deployments": []} if body is None else {"url": "dbx-new.vercel.app"}

    monkeypatch.setattr(vp, "http_json", fake_http)
    assert vp.main(["trigger"]) == 0
    assert "dbx-new.vercel.app" in capsys.readouterr().out


def test_cli_reports_errors_as_annotations(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _cli_env(monkeypatch, "")
    monkeypatch.setattr(vp, "http_json", lambda *a, **k: [pr()])
    assert vp.main(["trigger"]) == 1
    assert "::error title=preview-trigger::VERCEL_TOKEN" in capsys.readouterr().out


def test_cli_usage() -> None:
    assert vp.main([]) == 2
    assert vp.main(["ignore"]) == 2


def test_vercel_json_turns_git_deployments_off() -> None:
    config = json.loads((ROOT / "vercel.json").read_text())
    assert config["git"] == {"deploymentEnabled": False}
    assert "ignoreCommand" not in config
