"""Release gate and version tag (DRO-78), against GitHub API payloads recorded from this repo.

The fixtures under fixtures/release/ are real responses (2026-12-14), trimmed to the fields the
code reads: PR #42 (critical, merged by the code owner), PR #36 (high, auto-merged by the bot),
PR #40's reviews (a code owner APPROVE on HEAD) and a compare between their merge commits.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml

from deploy import release
from deploy.release import (
    MergedPR,
    ReleaseError,
    gate,
    latest_release,
    next_version,
    publish,
)
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).parent / "fixtures" / "release"
POLICY = Policy.load(ROOT / "policy" / "tiers.yml")
OWNERS = frozenset({"kurbatovivann"})
HEAD = "9277c1621bc85ade24795a09aad6660bb6ce8feb"  # PR #42's merge commit
BASE = "e674627b91263e49bee86a4bd8466c7730d84aed"  # PR #36's merge commit
BOT = "dropbox-python-agent[bot]"
RUNS_BASE = f"actions/workflows/deploy.yml/runs?head_sha={BASE}&branch=main&status=success"


def load(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def tag(name: str, sha: str) -> dict[str, Any]:
    return {"name": name, "commit": {"sha": sha}}


def rel(name: str, sha: str, author: str = "github-actions[bot]") -> dict[str, Any]:
    """A GitHub Release; the workflow's own are authored by github-actions[bot] and record the
    deployed commit as target_commitish."""
    return {"tag_name": name, "target_commitish": sha, "author": {"login": author}, "draft": False}


def deployed(
    sha: str, conclusion: str = "success", branch: str = "main", event: str = "push"
) -> dict[str, Any]:
    """The Actions runs route: a run of deploy.yml for `sha` (GitHub filters on status)."""
    run = {
        "head_sha": sha,
        "head_branch": branch,
        "path": ".github/workflows/deploy.yml",
        "event": event,
        "conclusion": conclusion,
    }
    runs = [run] if conclusion == "success" else []
    return {
        f"actions/workflows/deploy.yml/runs?head_sha={sha}&branch=main&status=success": {
            "workflow_runs": runs
        }
    }


class FakeGitHub(GitHub):
    def __init__(self, routes: dict[str, Any]) -> None:
        super().__init__("KurbatovIvann/Dropbox-python", "t")
        self.routes = routes
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def get(self, path: str) -> Any:
        if path not in self.routes:
            raise SourceError(f"unexpected GET {path}")
        return self.routes[path]

    def get_all(self, path: str) -> list[Any]:
        result: list[Any] = self.get(path)
        return result

    def post(self, path: str, body: dict[str, Any]) -> Any:
        self.posts.append((path, body))
        return {}


@pytest.fixture(autouse=True)
def no_linear(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release, "linear_labels", lambda issue, key: frozenset())


def routes_since_tag(pr42: dict[str, Any] | None = None) -> dict[str, Any]:
    """A release tag on PR #36's merge commit, HEAD = PR #42's merge commit."""
    compare = load("compare")
    routes: dict[str, Any] = {
        "tags": [tag("v0.1.0", BASE), tag("nightly", HEAD)],
        "releases": [rel("v0.1.0", BASE)],
        **deployed(BASE),
        f"compare/{BASE}...{HEAD}?per_page=100&page=1": compare,
        f"commits/{HEAD}/pulls": load("commit-42-pulls"),
        "pulls/42": pr42 or load("pull-42"),
        "pulls/42/files": load("pull-42-files"),
        "pulls/36": load("pull-36"),
        "pulls/36/files": load("pull-36-files"),
    }
    # The other commits of the compare belong to PRs #39..#41; mapping them all to PR #36 keeps
    # the test small: each one is a merged PR into main.
    for commit in compare["commits"]:
        if commit["sha"] != HEAD:
            routes[f"commits/{commit['sha']}/pulls"] = [
                {
                    "number": 36,
                    "merged_at": "x",
                    "merge_commit_sha": commit["sha"],
                    "base": {"ref": "main"},
                }
            ]
    return routes


# ---------------------------------------------------------------- versions


def test_first_release_is_v0_1_0() -> None:
    assert next_version(None, ["fix(api): x"]) == (0, 1, 0)


@pytest.mark.parametrize(
    ("titles", "expected"),
    [
        (["fix(api): a", "chore: b"], (0, 4, 3)),
        (["fix(api): a", "feat(web): b [DRO-81]"], (0, 5, 0)),
        (["refactor(api)!: drop v0 routes"], (0, 5, 0)),
        (["Feat: capitalised"], (0, 5, 0)),
        (["feature: not conventional"], (0, 4, 3)),
        ([], (0, 4, 3)),
    ],
)
def test_bump(titles: list[str], expected: tuple[int, int, int]) -> None:
    assert next_version((0, 4, 2), titles) == expected


def test_latest_release_ignores_other_tags_and_compares_numerically() -> None:
    tags = [tag("v0.9.0", "a"), tag("v0.10.0", "b"), tag("nightly", "c"), tag("v1.0", "d")]
    trusted = {"v0.9.0": "a", "v0.10.0": "b", "nightly": "c", "v1.0": "d"}
    assert latest_release(tags, trusted) == ("v0.10.0", "b")
    assert latest_release([tag("v01.0.0", "x")], {"v01.0.0": "x"}) is None


def test_only_releases_published_by_the_workflow_count() -> None:
    releases = [
        rel("v0.1.0", BASE),
        rel("v9.9.9", HEAD, "KurbatovIvann"),
        rel("v0.3.0", HEAD) | {"draft": True},
        rel("v0.4.0", "main"),  # not a recorded sha
    ]
    assert release.release_tags(releases) == {"v0.1.0": BASE}


def test_a_moved_release_tag_fails_closed() -> None:
    """Force-pushing the newest release tag onto HEAD must not empty the range."""
    routes = routes_since_tag()
    routes["tags"] = [tag("v0.1.0", HEAD)]
    with pytest.raises(ReleaseError, match="moved"):
        gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")


@pytest.mark.parametrize(
    "deploy",
    [
        {"workflow_runs": []},
        deployed(BASE, branch="evil")[RUNS_BASE],
        deployed(BASE, event="pull_request")[RUNS_BASE],
    ],
    ids=["no-successful-run", "run-on-another-branch", "run-from-another-event"],
)
def test_a_release_without_a_successful_deploy_run_fails_closed(deploy: dict[str, Any]) -> None:
    """A bot-authored Release from some other workflow run, on a commit never deployed."""
    routes = routes_since_tag()
    routes[RUNS_BASE] = deploy
    with pytest.raises(ReleaseError, match=r"no successful deploy\.yml run"):
        gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")


def test_a_released_commit_deployed_again_keeps_the_baseline() -> None:
    """A dispatch of an older commit or an untagged deploy must not deadlock the gate: the
    release's own successful run is what counts, whatever deployed after it."""
    routes = routes_since_tag()
    routes[RUNS_BASE]["workflow_runs"].append(
        {
            "head_sha": BASE,
            "head_branch": "main",
            "path": ".github/workflows/deploy.yml",
            "event": "workflow_dispatch",
            "conclusion": "success",
        }
    )
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert result.previous == "v0.1.0"


def test_a_hand_made_tag_does_not_move_the_baseline() -> None:
    """A writer pushes v9.9.9 onto HEAD: the gate still checks every PR since v0.1.0."""
    routes = routes_since_tag()
    routes["tags"] = [tag("v9.9.9", HEAD), tag("v0.1.0", BASE)]
    routes["releases"] = [rel("v0.1.0", BASE)]
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert result.previous == "v0.1.0"
    assert [p.number for p in result.prs] == [36, 42]


def test_rebase_merged_pr_commits_belong_to_the_pr() -> None:
    """A rebase merge puts each commit on main; merge_commit_sha names only the last one."""
    first, last = "1" * 40, "2" * 40
    pr = {"number": 50, "merged_at": "x", "merge_commit_sha": last, "base": {"ref": "main"}}
    full = load("pull-36") | {"number": 50, "merge_commit_sha": last}
    routes = {
        "tags": [tag("v0.1.0", BASE)],
        "releases": [rel("v0.1.0", BASE)],
        **deployed(BASE),
        f"compare/{BASE}...{last}?per_page=100&page=1": {
            "status": "ahead",
            "total_commits": 2,
            "commits": [{"sha": first}, {"sha": last}],
        },
        f"commits/{first}/pulls": [pr],
        f"commits/{last}/pulls": [pr],
        "pulls/50": full,
        "pulls/50/files": load("pull-36-files"),
    }
    result = gate(FakeGitHub(routes), POLICY, OWNERS, last, "key")
    assert [p.number for p in result.prs] == [50]
    assert result.violations == []


def test_a_pr_merged_outside_the_range_does_not_cover_a_commit() -> None:
    """A commit whose PR merged in an earlier release (cherry-pick, direct push) fails closed."""
    routes = routes_since_tag()
    routes[f"commits/{HEAD}/pulls"] = [
        {"number": 7, "merged_at": "x", "merge_commit_sha": "f" * 40, "base": {"ref": "main"}}
    ]
    with pytest.raises(ReleaseError, match="not merged through a pull request"):
        gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")


# ---------------------------------------------------------------- the gate


def test_critical_pr_merged_by_the_code_owner_passes() -> None:
    result = gate(FakeGitHub(routes_since_tag()), POLICY, OWNERS, HEAD, "key")
    assert result.violations == []
    assert result.previous == "v0.1.0"
    assert [p.number for p in result.prs] == [36, 42]
    assert result.version == "v0.2.0"  # PR #36 is a feat
    assert (
        "#42: critical (path .github/workflows/sweep-uploads.yml), merged by code owner"
        in (result.lines[1])
    )
    assert result.lines[0] == "#36: high"


def test_critical_pr_without_approval_fails() -> None:
    pr42 = load("pull-42") | {"merged_by": {"login": BOT}}
    routes = routes_since_tag(pr42)
    routes["pulls/42/reviews"] = []
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert len(result.violations) == 1
    assert result.violations[0].startswith("PR #42 is tier critical")


def test_code_owner_approval_must_be_on_the_merged_head() -> None:
    reviews = load("pull-40-reviews")  # KurbatovIvann APPROVED e0871fb…, PR #40's HEAD
    pr = MergedPR(40, "ci(deploy): x", BOT, BOT, "e0871fb837c584ad80d69fe094ad817000c7d5cf")
    gh = FakeGitHub({"pulls/40/reviews": reviews})
    assert release.approval(gh, pr, OWNERS) == "approved on HEAD by kurbatovivann"
    stale = MergedPR(40, "ci(deploy): x", BOT, BOT, "f" * 40)
    assert release.approval(gh, stale, OWNERS) is None


def test_linear_risk_label_raises_the_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        release,
        "linear_labels",
        lambda issue, key: frozenset({"risk:critical"}) if issue == "DRO-61" else frozenset(),
    )
    routes = routes_since_tag()
    routes["pulls/36/reviews"] = load("pull-36-reviews")  # none; auto-merged by the bot
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert result.violations and result.violations[0].startswith("PR #36 is tier critical")
    assert "risk label critical" in result.violations[0]


def test_unreadable_linear_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(issue: str, key: str) -> frozenset[str]:
        raise SourceError("LINEAR_API_KEY is not set")

    monkeypatch.setattr(release, "linear_labels", boom)
    with pytest.raises(SourceError):
        gate(FakeGitHub(routes_since_tag()), POLICY, OWNERS, HEAD, "")


def test_commit_without_a_pull_request_fails_closed() -> None:
    routes = routes_since_tag()
    routes[f"commits/{HEAD}/pulls"] = []
    with pytest.raises(ReleaseError, match="not merged through a pull request"):
        gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")


def test_rerun_of_a_released_commit_needs_no_tag() -> None:
    routes = {
        "tags": [tag("v0.1.0", HEAD)],
        "releases": [rel("v0.1.0", HEAD)],
        **deployed(HEAD),
        f"compare/{HEAD}...{HEAD}?per_page=100&page=1": {"status": "identical", "commits": []},
    }
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert (result.version, result.prs, result.violations) == ("", [], [])


def test_tag_not_on_main_fails_closed() -> None:
    routes = {
        "tags": [tag("v0.1.0", BASE)],
        "releases": [rel("v0.1.0", BASE)],
        **deployed(BASE),
        f"compare/{BASE}...{HEAD}?per_page=100&page=1": {"status": "diverged", "commits": []},
    }
    with pytest.raises(ReleaseError, match="not an ancestor"):
        gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")


def test_compare_is_paged() -> None:
    page1 = {"status": "ahead", "total_commits": 101, "commits": [{"sha": "1"}] * 100}
    page2 = {"status": "ahead", "total_commits": 101, "commits": [{"sha": "2"}]}
    gh = FakeGitHub(
        {
            "compare/a...b?per_page=100&page=1": page1,
            "compare/a...b?per_page=100&page=2": page2,
        }
    )
    assert len(release.compare_commits(gh, "a", "b")) == 101


def test_first_release_checks_every_merged_pr() -> None:
    routes = {
        "tags": [tag("v0.5.0", BASE)],  # hand-made: no Release by the workflow
        "releases": [],
        "pulls?state=closed&base=main&sort=created&direction=asc": [
            {"number": 42, "merged_at": "2026-12-14T12:19:05Z"},
            {"number": 15, "merged_at": None},  # closed without merge: not shipped
            {"number": 36, "merged_at": "2026-12-14T09:06:13Z"},
        ],
        "pulls/42": load("pull-42"),
        "pulls/42/files": load("pull-42-files"),
        "pulls/36": load("pull-36"),
        "pulls/36/files": load("pull-36-files"),
    }
    result = gate(FakeGitHub(routes), POLICY, OWNERS, HEAD, "key")
    assert [p.number for p in result.prs] == [36, 42]
    assert (result.previous, result.version, result.violations) == ("", "v0.1.0", [])


# ---------------------------------------------------------------- publish


PRS = [MergedPR(42, "ci(infra): run the upload sweep [DRO-41]", BOT, "KurbatovIvann", "1" * 40)]


def test_publish_creates_the_tag_and_release_on_the_deployed_commit() -> None:
    gh = FakeGitHub({"tags": [tag("v0.1.0", BASE)], "releases": [rel("v0.1.0", BASE)]})
    assert "tagged" in publish(gh, "v0.2.0", HEAD, PRS)
    [(path, body)] = gh.posts
    assert path == "releases"
    assert body["tag_name"] == "v0.2.0"
    assert body["target_commitish"] == HEAD
    assert f"Deployed commit {HEAD}." in body["body"]
    assert f"- #42 ci(infra): run the upload sweep [DRO-41] (@{BOT})" in body["body"]


def test_publish_is_idempotent() -> None:
    gh = FakeGitHub({"tags": [tag("v0.2.0", HEAD)], "releases": [rel("v0.2.0", HEAD)]})
    assert "already released" in publish(gh, "v0.2.0", HEAD, PRS)
    assert gh.posts == []


@pytest.mark.parametrize(
    ("version", "tags", "match"),
    [
        ("0.2.0", [], "not a release tag"),
        ("v0.2.0", [tag("v0.2.0", BASE)], "another commit"),
        ("v0.2.0", [tag("v0.3.0", BASE)], "not newer"),
    ],
)
def test_publish_refuses(version: str, tags: list[dict[str, Any]], match: str) -> None:
    gh = FakeGitHub({"tags": tags, "releases": [rel(t["name"], t["commit"]["sha"]) for t in tags]})
    with pytest.raises(ReleaseError, match=match):
        publish(gh, version, HEAD, PRS)
    assert gh.posts == []


def test_publish_ignores_a_higher_hand_made_tag() -> None:
    gh = FakeGitHub({"tags": [tag("v9.9.9", BASE)], "releases": [rel("v9.9.9", BASE, "someone")]})
    assert "tagged" in publish(gh, "v0.1.0", HEAD, PRS)


def test_publish_needs_a_full_sha() -> None:
    with pytest.raises(ReleaseError, match="full commit sha"):
        publish(FakeGitHub({}), "v0.2.0", "abc", PRS)


# ---------------------------------------------------------------- CLI


def test_check_writes_outputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, summary = tmp_path / "out", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert release._check(FakeGitHub(routes_since_tag())) == 0
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    assert lines["version"] == "v0.2.0"
    assert [p["number"] for p in json.loads(lines["prs"])] == [36, 42]
    assert "2 PR(s) since v0.1.0" in summary.read_text()
    assert "next release v0.2.0" in capsys.readouterr().out


def test_check_failure_is_an_error_annotation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = routes_since_tag()
    routes[f"commits/{HEAD}/pulls"] = []
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    assert release._check(FakeGitHub(routes)) == 1
    assert "::error title=release gate::commit 9277c1621bc8" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_publish_cli_round_trips_the_check_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    monkeypatch.setenv("VERSION", "v0.2.0")
    monkeypatch.setenv("PRS", json.dumps([asdict(p) for p in PRS]))
    gh = FakeGitHub({"tags": [], "releases": []})
    assert release._publish(gh) == 0
    assert gh.posts[0][1]["tag_name"] == "v0.2.0"
    monkeypatch.setenv("PRS", "not json")
    assert release._publish(gh) == 1
    assert "::error title=release tag::" in capsys.readouterr().out


# ---------------------------------------------------------------- deploy.yml wiring


def test_deploy_workflow_gates_before_migrating_and_tags_only_after_success() -> None:
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text())
    jobs = wf["jobs"]
    assert wf["permissions"] == {}
    gate_job, deploy, tag_job = jobs["release-gate"], jobs["deploy"], jobs["tag"]
    # The gate runs before the job that migrates, and with read-only permissions.
    assert deploy["needs"] == "release-gate"
    assert set(gate_job["permissions"].values()) == {"read"}
    assert "python -m deploy.release check" in gate_job["steps"][-1]["run"]
    # Only the tag job writes contents, and it needs a successful deploy: no explicit status
    # function in its `if`, so GitHub adds success() and a failed or rolled-back deploy skips it.
    assert deploy["permissions"]["contents"] == "read"
    assert tag_job["permissions"] == {"contents": "write"}
    assert set(tag_job["needs"]) == {"release-gate", "deploy"}
    for fn in ("always()", "failure()", "cancelled()"):
        assert fn not in tag_job["if"]
    publish_step = tag_job["steps"][-1]
    assert "python -m deploy.release publish" in publish_step["run"]
    assert publish_step["env"]["VERSION"] == "${{ needs.release-gate.outputs.version }}"


def test_deploy_drops_the_microsoft_apt_source_before_the_browser_install() -> None:
    """DRO-86: a broken packages.microsoft.com source must not fail `playwright --with-deps`."""
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text())
    names = [step.get("name", "") for step in wf["jobs"]["deploy"]["steps"]]
    drop = names.index("Drop the runner's Microsoft apt source")
    assert drop + 1 == names.index("Install Playwright Chromium")
    run = wf["jobs"]["deploy"]["steps"][drop]["run"]
    # Compare whole lines (not a substring check) so the source selector cannot silently widen.
    lines = [line.strip() for line in run.splitlines()]
    assert lines[0] == (
        "mapfile -t ms < <(grep -rlF packages.microsoft.com /etc/apt/sources.list.d/ "
        "2>/dev/null || true)"
    )
