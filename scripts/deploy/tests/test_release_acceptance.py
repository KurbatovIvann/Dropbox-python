"""Acceptance tests for DRO-78 (release gate and version tag), written by QA from the spec.

One section per "Done when" criterion of DRO-78. GitHub is replaced by an in-memory fake that
answers the REST paths the gate reads; the tier comes from the real policy/tiers.yml and the real
CODEOWNERS, so "critical" and "code owner" mean what they mean for the merge.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from deploy import release
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError, code_owners

ROOT = Path(__file__).resolve().parents[3]
OWNER = "KurbatovIvann"  # the only individual in .github/CODEOWNERS
BOT = "dropbox-python-agent[bot]"
TAG_SHA = "a" * 40
HEAD = "f" * 40


def sha(n: int) -> str:
    return f"{n:040x}"


def pr_payload(
    number: int, title: str, *, merged_by: str = BOT, labels: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "user": {"login": BOT},
        "merged_by": {"login": merged_by},
        "merged_at": "2026-12-14T10:00:00Z",
        "merge_commit_sha": sha(number),
        "base": {"ref": "main"},
        "head": {"sha": sha(1000 + number), "ref": f"dro-{number}-x"},
        "labels": [{"name": name} for name in labels],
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


def repo(
    prs: list[tuple[dict[str, Any], list[str], list[dict[str, Any]]]],
    tags: list[dict[str, Any]] | None = None,
) -> FakeGitHub:
    """A repo whose last release tag is on TAG_SHA (unless `tags` says otherwise) and whose main
    gained one squash commit per PR up to HEAD. Each entry: (PR, changed paths, reviews)."""
    tags = [{"name": "v0.3.1", "commit": {"sha": TAG_SHA}}] if tags is None else tags
    commits = [pr["merge_commit_sha"] for pr, _, _ in prs]
    routes: dict[str, Any] = {
        "tags": tags,
        # Only tags whose Release the workflow published count as releases (review of 3efbec7).
        "releases": [
            {
                "tag_name": t["name"],
                "target_commitish": t["commit"]["sha"],
                "author": {"login": "github-actions[bot]"},
                "draft": False,
            }
            for t in tags
        ],
        # ...and a deploy.yml run on main succeeded on the released commit.
        f"actions/workflows/deploy.yml/runs?head_sha={TAG_SHA}&branch=main&status=success": {
            "workflow_runs": [
                {
                    "head_sha": TAG_SHA,
                    "head_branch": "main",
                    "path": ".github/workflows/deploy.yml",
                    "event": "push",
                    "conclusion": "success",
                }
            ]
        },
        f"compare/{TAG_SHA}...{HEAD}?per_page=100&page=1": {
            "status": "ahead",
            "total_commits": len(commits),
            "commits": [{"sha": c} for c in commits],
        },
        "pulls?state=closed&base=main&sort=created&direction=asc": [pr for pr, _, _ in prs],
    }
    for pr, paths, reviews in prs:
        n = pr["number"]
        routes[f"commits/{pr['merge_commit_sha']}/pulls"] = [pr]
        routes[f"pulls/{n}"] = pr
        routes[f"pulls/{n}/files"] = [{"filename": p, "status": "modified"} for p in paths]
        routes[f"pulls/{n}/reviews"] = reviews
    return FakeGitHub(routes)


def review(user: str, state: str, commit: str) -> dict[str, Any]:
    return {"user": {"login": user}, "state": state, "commit_id": commit}


CRITICAL_PATH = ".github/workflows/deploy.yml"
LOW_PATH = "docs/runbooks/deploy.md"


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(release, "linear_labels", lambda issue, key: frozenset())
    monkeypatch.setenv("GITHUB_SHA", HEAD)
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    return out


def outputs(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def workflow() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
    )
    return data


# ---------------------------------------------------------------- AC1: the gate before migrating


def test_ac1_gate_job_runs_before_the_job_that_migrates_and_blocks_it() -> None:
    jobs = workflow()["jobs"]
    migrating = [
        name
        for name, job in jobs.items()
        if any("migrate" in str(step.get("run", "")) for step in job.get("steps", []))
    ]
    assert migrating, "no job runs the migration"
    for name in migrating:
        needs = jobs[name].get("needs")
        needs = [needs] if isinstance(needs, str) else list(needs or [])
        assert "release-gate" in needs, f"{name} does not wait for the release gate"
        cond = str(jobs[name].get("if", ""))
        for fn in ("always()", "failure()", "cancelled()"):
            assert fn not in cond, f"{name} would run even when the gate failed"
    gate_steps = jobs["release-gate"]["steps"]
    assert not any("migrate" in str(s.get("run", "")) for s in gate_steps)
    assert any("deploy.release check" in str(s.get("run", "")) for s in gate_steps)


def test_ac1_critical_pr_without_code_owner_approval_fails_the_gate(
    env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = pr_payload(51, "ci(deploy): change the pipeline [DRO-90]")
    ok = pr_payload(52, "fix(api): small fix [DRO-91]")
    gh = repo([(bad, [CRITICAL_PATH], []), (ok, [LOW_PATH], [])])
    assert release._check(gh) == 1
    out = capsys.readouterr().out
    assert "::error title=release gate::PR #51 is tier critical" in out
    assert "#52" not in "".join(line for line in out.splitlines() if "::error" in line)
    assert outputs(env).get("version", "") == ""  # nothing for the tag job


def test_ac1_approval_on_an_older_commit_is_not_enough() -> None:
    pr = pr_payload(53, "ci(deploy): x [DRO-90]")
    old = review(OWNER, "APPROVED", sha(9999))
    gh = repo([(pr, [CRITICAL_PATH], [old])])
    result = release.gate(gh, _policy(), _owners(), HEAD, "k")
    assert [v.split(" ")[1] for v in result.violations] == ["#53"]


def test_ac1_approval_on_merged_head_passes() -> None:
    pr = pr_payload(54, "ci(deploy): x [DRO-90]")
    gh = repo([(pr, [CRITICAL_PATH], [review(OWNER, "APPROVED", pr["head"]["sha"])])])
    result = release.gate(gh, _policy(), _owners(), HEAD, "k")
    assert result.violations == []


def test_ac1_approval_by_someone_who_is_not_a_code_owner_fails() -> None:
    pr = pr_payload(55, "ci(deploy): x [DRO-90]")
    gh = repo([(pr, [CRITICAL_PATH], [review("someone-else", "APPROVED", pr["head"]["sha"])])])
    result = release.gate(gh, _policy(), _owners(), HEAD, "k")
    assert len(result.violations) == 1


def test_ac1_dismissed_code_owner_approval_fails() -> None:
    pr = pr_payload(56, "ci(deploy): x [DRO-90]")
    head = pr["head"]["sha"]
    reviews = [review(OWNER, "APPROVED", head), review(OWNER, "DISMISSED", head)]
    gh = repo([(pr, [CRITICAL_PATH], reviews)])
    assert len(release.gate(gh, _policy(), _owners(), HEAD, "k").violations) == 1


def test_ac1_merged_by_the_code_owner_passes_pre_dro3() -> None:
    pr = pr_payload(57, "ci(deploy): x [DRO-90]", merged_by=OWNER)
    gh = repo([(pr, [CRITICAL_PATH], [])])
    assert release.gate(gh, _policy(), _owners(), HEAD, "k").violations == []


def test_ac1_critical_by_pr_label_uses_merge_policy_tiers() -> None:
    # Only docs change, but the PR carries risk:critical: merge-policy calls that critical.
    pr = pr_payload(58, "docs: x [DRO-90]", labels=("risk:critical",))
    gh = repo([(pr, [LOW_PATH], [])])
    assert len(release.gate(gh, _policy(), _owners(), HEAD, "k").violations) == 1


def test_ac1_only_prs_since_the_last_release_tag_are_checked() -> None:
    # PR #50 is unapproved and critical but shipped before v0.3.1: not part of this release.
    shipped = pr_payload(50, "ci(deploy): old [DRO-80]")
    new = pr_payload(59, "fix(api): x [DRO-91]")
    gh = repo([(new, [LOW_PATH], [])])
    gh.routes["pulls/50"] = shipped
    result = release.gate(gh, _policy(), _owners(), HEAD, "k")
    assert [p.number for p in result.prs] == [59]
    assert result.violations == []


def test_ac1_unreadable_github_fails_closed(env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pr = pr_payload(60, "fix(api): x [DRO-91]")
    gh = repo([(pr, [LOW_PATH], [])])
    del gh.routes["pulls/60/files"]
    assert release._check(gh) == 1
    assert "production unchanged" in capsys.readouterr().out
    assert outputs(env).get("version", "") == ""


# ---------------------------------------------------------------- AC2: tag after a good deploy


@pytest.mark.parametrize(
    ("titles", "expected"),
    [
        (["fix(api): a", "chore(infra): b", "ci(deploy): c", "docs: d"], "v0.3.2"),
        (["fix(api): a", "feat(web): b [DRO-9]"], "v0.4.0"),
        (["feat(api): only feature"], "v0.4.0"),
        (["test(api): acceptance tests"], "v0.3.2"),
    ],
)
def test_ac2_minor_for_any_feat_otherwise_patch(titles: list[str], expected: str) -> None:
    prs: list[tuple[dict[str, Any], list[str], list[dict[str, Any]]]] = [
        (pr_payload(70 + i, t), [LOW_PATH], []) for i, t in enumerate(titles)
    ]
    result = release.gate(repo(prs), _policy(), _owners(), HEAD, "k")
    assert result.violations == []
    assert result.version == expected


def test_ac2_check_then_publish_tags_the_deployed_commit_with_the_pr_list(env: Path) -> None:
    a = pr_payload(80, "feat(web): browse folders [DRO-92]")
    b = pr_payload(81, "fix(api): typo [DRO-93]")
    gh = repo([(a, [LOW_PATH], []), (b, [LOW_PATH], [])])
    assert release._check(gh) == 0
    out = outputs(env)
    assert out["version"] == "v0.4.0"

    # The tag job gets exactly these outputs through the workflow env.
    tag_env = workflow()["jobs"]["tag"]["steps"][-1]["env"]
    assert tag_env["VERSION"] == "${{ needs.release-gate.outputs.version }}"
    assert tag_env["PRS"] == "${{ needs.release-gate.outputs.prs }}"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("VERSION", out["version"])
        mp.setenv("PRS", out["prs"])
        assert release._publish(gh) == 0
    [(path, body)] = gh.posts
    assert path == "releases"
    assert body["tag_name"] == "v0.4.0"
    assert body["target_commitish"] == HEAD
    assert "#80 feat(web): browse folders [DRO-92]" in body["body"]
    assert "#81 fix(api): typo [DRO-93]" in body["body"]


def test_ac2_only_the_tag_job_can_write_contents() -> None:
    wf = workflow()
    assert wf.get("permissions") in ({}, None) or "write" not in str(wf["permissions"])
    for name, job in wf["jobs"].items():
        perms = job.get("permissions", {})
        if name == "tag":
            assert perms.get("contents") == "write"
        else:
            assert perms.get("contents") != "write", f"{name} can write contents"


# ---------------------------------------------------------------- AC3: no tag after a rollback


def test_ac3_tag_job_needs_a_successful_deploy() -> None:
    tag = workflow()["jobs"]["tag"]
    needs = [tag["needs"]] if isinstance(tag["needs"], str) else tag["needs"]
    assert "deploy" in needs
    # No status function: GitHub applies success(), so a failed (rolled-back) deploy skips it.
    cond = str(tag.get("if", ""))
    for fn in ("always()", "failure()", "cancelled()", "!cancelled()"):
        assert fn not in cond
    # The deploy job ends in deploy.sh release, which exits non-zero after a rollback
    # (finish(): exit $((rc == 0 ? 1 : rc))), so `deploy` fails and `tag` is skipped.
    deploy_steps = workflow()["jobs"]["deploy"]["steps"]
    assert ".github/scripts/deploy.sh release" in deploy_steps[-1]["run"]
    assert "continue-on-error" not in deploy_steps[-1]
    assert "continue-on-error" not in workflow()["jobs"]["deploy"]
    script = (ROOT / ".github" / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    assert "exit $((rc == 0 ? 1 : rc))" in script


# ---------------------------------------------------------------- AC4: the first run is v0.1.0


@pytest.mark.parametrize(
    "tags",
    [
        [],
        [
            {"name": "nightly", "commit": {"sha": TAG_SHA}},
            {"name": "v1.0", "commit": {"sha": TAG_SHA}},
        ],
    ],
    ids=["no-tags", "only-non-release-tags"],
)
def test_ac4_first_run_creates_v0_1_0(tags: list[dict[str, Any]], env: Path) -> None:
    feat = pr_payload(1, "feat(api): first feature [DRO-1]")
    fix = pr_payload(2, "fix(api): x [DRO-2]")
    gh = repo([(feat, [LOW_PATH], []), (fix, [LOW_PATH], [])], tags=tags)
    assert release._check(gh) == 0
    out = outputs(env)
    assert out["version"] == "v0.1.0"
    assert [p["number"] for p in json.loads(out["prs"])] == [1, 2]


def test_ac4_first_run_still_gates_every_merged_pr() -> None:
    bad = pr_payload(3, "ci(deploy): x [DRO-3]")
    gh = repo([(bad, [CRITICAL_PATH], [])], tags=[])
    result = release.gate(gh, _policy(), _owners(), HEAD, "k")
    assert len(result.violations) == 1


# ---------------------------------------------------------------- helpers


def _policy() -> Policy:
    return Policy.load(ROOT / "policy" / "tiers.yml")


def _owners() -> frozenset[str]:
    return code_owners(ROOT / ".github" / "CODEOWNERS")
