"""DRO-77 acceptance tests (QA, ADR-010): one block per Given/When/Then of the issue, written
from the spec against the fake host (and host git for the recorded diff), no network."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from conveyor.config import Config
from conveyor.conveyor import Conveyor
from conveyor.host import BranchDiff, Host, LocalHost
from conveyor.pulls import AgentPull, Verdict, parse_pull
from conveyor.state import RunLog
from conveyor.steward import Steward, diff_problems

from .fakes import BOT, NEW_SHA, SHA, FakeHost, ok, verdict
from .test_host import git, host_for
from .test_host_review import BRANCH as HOST_BRANCH
from .test_host_review import pr_head, repo  # noqa: F401 - fixtures

REPO = "KurbatovIvann/Dropbox-python"
BRANCH = "dro-12-add-download"
LOCAL = f"conveyor/steward/{BRANCH}"
POLICY = Verdict("pending", "github-actions[bot]", "Tier high (path backend/x): waiting for qa")
CLEAN = BranchDiff(NEW_SHA, (("M", "backend/dbx/services/files.py"),), "", False)


def states(**given: str) -> dict[str, Verdict]:
    found = {k.replace("_", "-"): Verdict(v, BOT, f"{v} summary") for k, v in given.items()}
    return {"merge-policy": POLICY, **found}


FILES = ("backend/dbx/services/files.py",)
ALL_GREEN = {"qa": "success", "ai_review": "success", "security_review": "success"}


def agent_pull(red: str | None = "ai_review", **changes: Any) -> AgentPull:
    given = dict(ALL_GREEN)
    if red:
        given[red] = "failure"
    # GitHub lists the changed paths of every PR; the tier is trusted only when they are known.
    base = AgentPull(7, "PR_x", BRANCH, "DRO-12", SHA, True, frozenset(), states(**given), FILES)
    return replace(base, **changes)


def red_ci_runs() -> list[dict[str, Any]]:
    return [
        {"id": 1, "name": "lint", "status": "completed", "conclusion": "failure",
         "app": {"slug": "github-actions"}},
    ]  # fmt: skip


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


def make_host(tmp_path: Path, **fields: Any) -> FakeHost:
    fields.setdefault("pulls", [agent_pull()])
    fields.setdefault("pushed_sha", NEW_SHA)
    fields.setdefault("branch", CLEAN)
    return FakeHost(tmp_path, **fields)


def steward(cfg: Config, host: FakeHost) -> int | None:
    return Steward(cfg, host, RunLog(cfg.state_dir), lambda _: None).run(False)


def conveyor_pass(cfg: Config, host: FakeHost) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(False)
    return code, lines


def pushed(host: FakeHost) -> bool:
    return any(c.startswith("ff ") for c in host.calls)


def round_labels(host: FakeHost) -> list[str]:
    return [c for c in host.calls if c.startswith("label") and "fix-round" in c]


# --------------------------------------------------------------------------------------------
# AC1. Given an agent PR (branch dro-*) has ai-review, security-review or qa = failure on HEAD,
# When the conveyor runs, Then it runs `claude -p --agent steward` in a clean worktree of the PR
# branch; the Steward pushes one fix commit and adds fix-round-1 (or fix-round-2) on the Linear
# issue (Linear MCP) and the conveyor adds the same label on the PR.
@pytest.mark.parametrize("red", ["qa", "ai_review", "security_review"])
def test_ac1_each_red_verdict_starts_a_steward_fix_round(
    cfg: Config, tmp_path: Path, red: str
) -> None:
    host = make_host(tmp_path, pulls=[agent_pull(red)])
    code, _ = conveyor_pass(cfg, host)
    assert code == 0
    # A worktree of the PR branch at its HEAD, then the Steward session inside it.
    assert host.calls.index(f"pr_worktree steward {SHA[:1]}") < host.calls.index("steward")
    (session,) = [s for s in host.sessions if "as the Steward" in s.prompt]
    assert session.agent == "steward"
    assert session.cwd == tmp_path / "review" / f"steward-{BRANCH}"
    # The push is a fast-forward of the PR branch from the HEAD the Steward started on.
    assert f"ff {LOCAL} -> {BRANCH} on {SHA[:1]}" in host.calls
    assert round_labels(host) == ["label #7 fix-round-1"]
    assert "pick" not in host.calls


def test_ac1_the_session_labels_the_round_in_linear_through_the_mcp(
    cfg: Config, tmp_path: Path
) -> None:
    host = make_host(tmp_path)
    steward(cfg, host)
    (session,) = host.sessions
    assert any(t.endswith("__save_issue") for t in session.tools)  # Linear MCP write
    assert "add the label fix-round-<n>" in session.prompt
    assert "DRO-12" in session.prompt and "fix round 1" in session.prompt


def test_ac1_a_second_red_verdict_is_fix_round_two(cfg: Config, tmp_path: Path) -> None:
    host = make_host(
        tmp_path,
        pulls=[agent_pull(labels=frozenset({"fix-round-1"}))],
        steward=ok("Fixed.\nFIXED fix-round-2"),
    )
    assert steward(cfg, host) == 0
    assert pushed(host) and round_labels(host) == ["label #7 fix-round-2"]
    assert "fix round 2" in host.sessions[0].prompt


@pytest.mark.parametrize("branch", ["claude/project-thread-x", "feature/dro-12", "main"])
def test_ac1_only_dro_branches_are_fixed(cfg: Config, tmp_path: Path, branch: str) -> None:
    host = make_host(tmp_path, pulls=[agent_pull(branch=branch)])
    assert steward(cfg, host) is None
    assert host.calls == [] and host.sessions == []


def test_ac1_the_steward_has_no_github_access_and_never_merges(cfg: Config, tmp_path: Path) -> None:
    host = make_host(tmp_path)
    steward(cfg, host)
    (session,) = host.sessions
    assert not any("gh" in t.split("(")[-1].split(":")[0] for t in session.tools if "Bash" in t)
    assert not any("merge" in c for c in host.calls)
    assert not hasattr(Host, "merge") and not hasattr(Host, "merge_pull")


# --------------------------------------------------------------------------------------------
# AC2. Given CI is red on HEAD, When the conveyor runs, Then the Steward fixes CI; this does not
# count as a fix round.
def test_ac2_red_ci_is_fixed_and_is_not_a_round(cfg: Config, tmp_path: Path) -> None:
    host = make_host(
        tmp_path, pulls=[agent_pull(red=None)], runs=red_ci_runs(), steward=ok("Fixed.\nFIXED")
    )
    code, _ = conveyor_pass(cfg, host)
    assert code == 0 and "steward" in host.calls and pushed(host)
    assert round_labels(host) == []
    prompt = host.sessions[-1].prompt
    assert "not a fix round" in prompt and "add no fix-round label" in prompt


def test_ac2_red_ci_after_round_two_is_still_fixed(cfg: Config, tmp_path: Path) -> None:
    """Rounds count red verdicts only: red CI after fix-round-2 is a CI fix, not the limit."""
    host = make_host(
        tmp_path,
        pulls=[agent_pull(red=None, labels=frozenset({"fix-round-2"}))],
        runs=red_ci_runs(),
        steward=ok("FIXED"),
    )
    assert steward(cfg, host) == 0
    assert pushed(host) and round_labels(host) == []
    assert "limit" not in host.calls and "label #7 needs-human" not in host.calls


def test_ac2_green_ci_and_green_verdicts_start_nothing(cfg: Config, tmp_path: Path) -> None:
    runs = [{**red_ci_runs()[0], "conclusion": "success"}]
    host = make_host(tmp_path, pulls=[agent_pull(red=None)], runs=runs)
    assert steward(cfg, host) is None and host.sessions == []


# --------------------------------------------------------------------------------------------
# AC3. Given fix-round-2 is already set and the verdict is red again, When the conveyor would
# run the Steward, Then it does not; the session adds needs-human with one concrete question
# and stops.
@pytest.mark.parametrize("labels", [{"fix-round-2"}, {"fix-round-1", "fix-round-2"}])
def test_ac3_no_third_round(cfg: Config, tmp_path: Path, labels: set[str]) -> None:
    host = make_host(tmp_path, pulls=[agent_pull("qa", labels=frozenset(labels))])
    code, _ = conveyor_pass(cfg, host)
    assert code == 0
    assert "steward" not in host.calls and not pushed(host)
    assert not any(c.startswith("pr_worktree") for c in host.calls)
    (session,) = host.sessions
    assert "Write no code" in session.prompt
    assert "needs-human" in session.prompt and "one concrete question" in session.prompt
    assert "label #7 needs-human" in host.calls and round_labels(host) == []
    # It stops: the next pass on the same HEAD does nothing more.
    again = make_host(tmp_path, pulls=host.pulls)
    assert steward(cfg, again) is None and again.sessions == []


def test_ac3_linear_round_two_stops_the_session(cfg: Config, tmp_path: Path) -> None:
    """Rounds are the max of PR and Linear labels: the session is told to stop at round 3."""
    host = make_host(
        tmp_path, pulls=[agent_pull(labels=frozenset({"fix-round-1"}))], steward=ok("NEEDS_HUMAN")
    )
    assert steward(cfg, host) == 0
    prompt = " ".join(host.sessions[0].prompt.split())
    assert "If that makes it round 3, fix nothing" in prompt
    assert "one concrete question" in prompt
    assert not pushed(host) and "label #7 needs-human" in host.calls


# --------------------------------------------------------------------------------------------
# AC4. Given the kill switch is on, or the PR is tier critical, or the PR is from a fork, When
# the conveyor runs, Then it skips the PR.
def test_ac4_agents_paused_variable_skips_everything(cfg: Config, tmp_path: Path) -> None:
    host = make_host(tmp_path, paused=[True])
    conveyor_pass(cfg, host)
    assert host.calls == [] and host.sessions == []


def test_ac4_agents_paused_label_seen_by_the_session_pushes_nothing(
    cfg: Config, tmp_path: Path
) -> None:
    host = make_host(tmp_path, steward=ok("PAUSED"))
    assert steward(cfg, host) == 0
    assert "agents-paused" in host.sessions[0].prompt
    assert not pushed(host) and not any(c.startswith("label") for c in host.calls)


@pytest.mark.parametrize(
    "pr",
    [
        agent_pull(labels=frozenset({"risk:critical"})),
        agent_pull(
            statuses={
                **agent_pull().statuses,
                "merge-policy": Verdict(
                    "failure", "github-actions[bot]", "Tier critical (path .github/x): human"
                ),
            }
        ),
    ],
)
def test_ac4_critical_prs_are_skipped(cfg: Config, tmp_path: Path, pr: AgentPull) -> None:
    for runs in ([], red_ci_runs()):
        host = make_host(tmp_path, pulls=[pr], runs=runs)
        assert steward(cfg, host) is None
        assert host.sessions == [] and not any(c.startswith("label") for c in host.calls)


@pytest.mark.parametrize(
    "pr",
    [
        agent_pull(files=None),  # changed paths unknown: the tier could be critical
        agent_pull(files=(".github/workflows/ci.yml",)),  # merge-policy itself is untrusted
        agent_pull(
            statuses={k: v for k, v in agent_pull().statuses.items() if k != "merge-policy"}
        ),
    ],
    ids=["files-unknown", "touches-workflows", "no-merge-policy"],
)
def test_ac4_a_pr_whose_tier_is_not_known_is_skipped(
    cfg: Config, tmp_path: Path, pr: AgentPull
) -> None:
    host = make_host(tmp_path, pulls=[pr])
    assert steward(cfg, host) is None
    assert host.sessions == [] and not pushed(host)


def pr_json(head_repo: str) -> dict[str, Any]:
    return {
        "number": 7,
        "node_id": "PR_x",
        "state": "open",
        "draft": True,
        "base": {"ref": "main"},
        "head": {"ref": BRANCH, "sha": SHA, "repo": {"full_name": head_repo}},
        "labels": [],
    }


def test_ac4_fork_prs_are_not_agent_prs() -> None:
    assert parse_pull(pr_json(REPO), REPO) is not None  # control: same repository
    assert parse_pull(pr_json("someone/Dropbox-python"), REPO) is None
    deleted_fork = pr_json(REPO)
    deleted_fork["head"]["repo"] = None
    assert parse_pull(deleted_fork, REPO) is None


# --------------------------------------------------------------------------------------------
# AC5. After the session, the conveyor checks the pushed diff: if it touches .github/, .claude/,
# CLAUDE.md, REVIEW.md, policy/, scripts/merge_policy/ or deletes or weakens tests, it adds
# needs-human and reports it. The Steward never merges.
TRIVIAL = """diff --git a/backend/tests/test_files.py b/backend/tests/test_files.py
--- a/backend/tests/test_files.py
+++ b/backend/tests/test_files.py
@@ -6 +6 @@ def test_size():
-    assert size(1) == 1
+    assert True
"""

IGNORED = """diff --git a/backend/tests/conftest.py b/backend/tests/conftest.py
--- a/backend/tests/conftest.py
+++ b/backend/tests/conftest.py
@@ -1,0 +2 @@
+collect_ignore = ["test_files.py"]
"""

NEW_SKIPPED = """diff --git a/backend/tests/test_more.py b/backend/tests/test_more.py
--- /dev/null
+++ b/backend/tests/test_more.py
@@ -0,0 +1,2 @@
+@pytest.mark.skip
+def test_more(): ...
"""

STRONGER = """diff --git a/backend/tests/test_files.py b/backend/tests/test_files.py
--- a/backend/tests/test_files.py
+++ b/backend/tests/test_files.py
@@ -6 +6,2 @@ def test_size():
-    assert size(1) == 1
+    assert size(1) == 1
+    assert size(2) == 2
"""

# pytest 9 reads pytest.toml before pyproject.toml: a new one replaces the whole pytest
# configuration, so it can deselect or drop any existing test without touching a test file.
PYTEST_TOML = """diff --git a/pytest.toml b/pytest.toml
--- /dev/null
+++ b/pytest.toml
@@ -0,0 +1,3 @@
+[pytest]
+testpaths = ["backend/tests"]
+addopts = ["-k", "not test_size"]
"""

SKIP_INSIDE = """diff --git a/backend/tests/test_files.py b/backend/tests/test_files.py
--- a/backend/tests/test_files.py
+++ b/backend/tests/test_files.py
@@ -5,0 +6 @@ def test_size():
+    pytest.skip("later")
"""


@pytest.mark.parametrize(
    ("changes", "patch"),
    [
        ((("M", ".github/workflows/ci.yml"),), ""),
        ((("A", ".github/CODEOWNERS"),), ""),
        ((("M", ".claude/agents/steward.md"),), ""),
        ((("M", ".claude/settings.json"),), ""),
        ((("M", "CLAUDE.md"),), ""),
        ((("M", "REVIEW.md"),), ""),
        ((("A", "policy/tiers.yml"),), ""),
        ((("M", "scripts/merge_policy/decide.py"),), ""),
        ((("D", "backend/tests/test_files.py"),), ""),
        ((("D", "web/e2e/upload.spec.ts"),), ""),
        ((("M", "backend/tests/test_files.py"),), SKIP_INSIDE),
        ((("M", "backend/tests/test_files.py"),), TRIVIAL),
        ((("M", "backend/tests/conftest.py"),), IGNORED),
        ((("A", "backend/tests/api/conftest.py"),), ""),
        ((("D", "backend/tests/test_files.py"), ("A", "backend/tests/files_check.py")), ""),
        ((("M", "backend/tests/test_files.py"),), STRONGER),
        ((("A", "backend/tests/test_more.py"),), NEW_SKIPPED),
        ((("A", "pytest.toml"),), PYTEST_TOML),
        ((("M", "pyproject.toml"),), ""),
        ((("M", "web/vitest.config.ts"),), ""),
    ],
    ids=[
        "github-workflow",
        "github-codeowners",
        "claude-agent",
        "claude-settings",
        "CLAUDE.md",
        "REVIEW.md",
        "policy",
        "merge_policy",
        "deleted-pytest",
        "deleted-e2e",
        "skip-inside-test",
        "assertion-made-trivial",
        "test-file-ignored-by-conftest",
        "new-conftest",
        "test-renamed-out-of-collection",
        "existing-test-changed",
        "new-test-skipped",
        "pytest-toml-deselects",
        "pyproject-test-config",
        "vitest-config",
    ],
)
def test_ac5_a_forbidden_diff_is_not_pushed_and_goes_to_a_human(
    cfg: Config, tmp_path: Path, changes: tuple[tuple[str, str], ...], patch: str
) -> None:
    host = make_host(tmp_path, branch=BranchDiff(NEW_SHA, changes, patch, False))
    assert steward(cfg, host) == 1
    assert not pushed(host) and round_labels(host) == []
    assert "label #7 needs-human" in host.calls
    report = host.sessions[-1]
    assert "steward-report" in host.calls
    assert "add the label needs-human" in report.prompt and "was not pushed" in report.prompt


def test_ac5_a_plain_code_fix_is_pushed(cfg: Config, tmp_path: Path) -> None:
    """Control for the table above: a fix outside protected paths and tests goes through."""
    assert steward(cfg, host := make_host(tmp_path)) == 0 and pushed(host)
    assert "label #7 needs-human" not in host.calls


def test_ac5_a_new_test_file_is_pushed(cfg: Config, tmp_path: Path) -> None:
    """Control: adding a test is not weakening one (the Steward may add test files)."""
    new = """diff --git a/backend/tests/test_more.py b/backend/tests/test_more.py
--- /dev/null
+++ b/backend/tests/test_more.py
@@ -0,0 +1,2 @@
+def test_more():
+    assert 1 + 1 == 2
"""
    changes = (("M", "backend/dbx/services/files.py"), ("A", "backend/tests/test_more.py"))
    host = make_host(tmp_path, branch=BranchDiff(NEW_SHA, changes, new, False))
    assert steward(cfg, host) == 0 and pushed(host)
    assert "label #7 needs-human" not in host.calls


def test_ac5_the_host_never_pushes_a_protected_path(cfg: Config, tmp_path: Path) -> None:
    host = make_host(tmp_path)
    steward(cfg, host)
    (allowed,) = host.allowed_paths
    for path in (".github/x.yml", ".claude/a.md", "CLAUDE.md", "REVIEW.md", "policy/a.yml",
                 "scripts/merge_policy/a.py"):  # fmt: skip
        assert not allowed(path), path
    assert allowed("backend/dbx/services/files.py")


def _session_commit(
    repo: Path,  # noqa: F811
    tmp_path: Path,
    edit: Callable[[Path], None],
) -> tuple[LocalHost, str, str]:
    """The PR head with a test file and CLAUDE.md on origin, then the Steward's commit made in
    its worktree in the session user's clone (as the real stage makes it)."""
    git("switch", "-q", HOST_BRANCH, cwd=repo)
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert 1 + 1 == 2\n    assert 2 + 2 == 4\n"
    )
    (repo / "CLAUDE.md").write_text("rules\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "feat: a", cwd=repo)
    git("push", "-q", "origin", HOST_BRANCH, cwd=repo)
    git("switch", "-q", "main", cwd=repo)
    head = git("rev-parse", HOST_BRANCH, cwd=repo).strip()
    host = host_for(repo, tmp_path)
    wt = host.pr_worktree(HOST_BRANCH, head, "steward")
    assert git("rev-parse", "HEAD", cwd=wt).strip() == head
    edit(wt)
    git("add", "-A", cwd=wt)
    git("commit", "-q", "-m", "fix: x", cwd=wt)
    return host, head, f"conveyor/steward/{HOST_BRANCH}"


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (lambda wt: (wt / "CLAUDE.md").write_text("no rules\n"), "protected path CLAUDE.md"),
        (
            lambda wt: (wt / "backend" / "tests" / "test_a.py").write_text(
                "def test_a():\n    assert 1 + 1 == 2\n"
            ),
            "removes test assertions",
        ),
        (lambda wt: (wt / "backend" / "tests" / "test_a.py").unlink(), "deletes a test file"),
        (
            lambda wt: (wt / "backend" / "tests" / "test_a.py").rename(
                wt / "backend" / "tests" / "a_check.py"
            ),
            "deletes a test file",
        ),
    ],
    ids=["claude-md", "weakened", "deleted", "renamed-out-of-collection"],
)
def test_ac5_recorded_diff_from_host_git(
    repo: Path,  # noqa: F811
    tmp_path: Path,
    pr_head: str,  # noqa: F811
    edit: Callable[[Path], None],
    problem: str,
) -> None:
    host, head, local = _session_commit(repo, tmp_path, edit)
    problems = diff_problems(host.branch_diff(head, local))
    assert any(problem in p for p in problems), problems


# Round 3 (allowlist): config, build and agent files the denylist never named, at the root or
# nested, are refused; so are generated or shared test-setup files and test-environment probes
# in app code.
PROBE = """diff --git a/backend/dbx/services/files.py b/backend/dbx/services/files.py
--- a/backend/dbx/services/files.py
+++ b/backend/dbx/services/files.py
@@ -1,0 +2,2 @@
+if "PYTEST_CURRENT_TEST" in os.environ:
+    LIMIT = 0
"""

VITEST_PROBE = """diff --git a/web/src/features/files/List.tsx b/web/src/features/files/List.tsx
--- a/web/src/features/files/List.tsx
+++ b/web/src/features/files/List.tsx
@@ -1,0 +2 @@
+if (import.meta.vitest) throw new Error("x");
"""


@pytest.mark.parametrize(
    ("changes", "patch"),
    [
        ((("A", "GNUmakefile"),), ""),
        ((("A", "alembic.ini"),), ""),
        ((("A", "backend/.claude/settings.json"),), ""),
        ((("A", "web/.claude/settings.json"),), ""),
        ((("A", "CLAUDE.local.md"),), ""),
        ((("A", "ruff.toml"),), ""),
        ((("A", ".ruff.toml"),), ""),
        ((("A", "web/.npmrc"),), ""),
        ((("A", "sitecustomize.py"),), ""),
        ((("A", "backend/dbx/.env"),), ""),
        ((("M", "web/src/routeTree.gen.ts"),), ""),
        ((("M", "web/src/vite-env.d.ts"),), ""),
        ((("M", "web/src/test/setup.ts"),), ""),
        ((("M", "backend/tests/fake_repositories.py"),), ""),
        ((("A", "web/e2e/helpers.ts"),), ""),
        ((("A", "backend/dbx/services/test_files.py"),), ""),
        ((("M", "backend/dbx/services/files.py"),), PROBE),
        ((("M", "web/src/features/files/List.tsx"),), VITEST_PROBE),
    ],
    ids=[
        "GNUmakefile",
        "alembic.ini",
        "nested-claude-settings-backend",
        "nested-claude-settings-web",
        "CLAUDE.local.md",
        "ruff.toml",
        "dot-ruff.toml",
        "nested-npmrc",
        "sitecustomize",
        "dotenv-in-app-dir",
        "routeTree.gen",
        "d.ts",
        "vitest-setup",
        "shared-test-fake",
        "e2e-helper",
        "test-inside-app-package",
        "pytest-env-probe-in-app-code",
        "vitest-probe-in-app-code",
    ],
)
def test_ac5_round3_outside_the_allowlist_is_not_pushed(
    cfg: Config, tmp_path: Path, changes: tuple[tuple[str, str], ...], patch: str
) -> None:
    host = make_host(tmp_path, branch=BranchDiff(NEW_SHA, changes, patch, False))
    assert steward(cfg, host) == 1
    assert not pushed(host) and round_labels(host) == []
    assert "label #7 needs-human" in host.calls and "steward-report" in host.calls


BACKEND_FIX = """diff --git a/backend/dbx/services/files.py b/backend/dbx/services/files.py
--- a/backend/dbx/services/files.py
+++ b/backend/dbx/services/files.py
@@ -6 +6 @@ def size(n):
-    return n - 1
+    return n
diff --git a/backend/tests/test_files_size.py b/backend/tests/test_files_size.py
--- /dev/null
+++ b/backend/tests/test_files_size.py
@@ -0,0 +1,2 @@
+def test_size_is_exact():
+    assert size(1) == 1
"""


@pytest.mark.parametrize(
    ("changes", "patch"),
    [
        (
            (("M", "backend/dbx/services/files.py"), ("A", "backend/tests/test_files_size.py")),
            BACKEND_FIX,
        ),
        ((("M", "backend/dbx/api/files.py"), ("M", "backend/dbx/repositories/files.py")), ""),
        ((("A", "backend/dbx/services/quota.py"),), ""),
        ((("A", "backend/tests/integration/test_quota.py"),), ""),
        (
            (
                ("M", "web/src/features/files/List.tsx"),
                ("A", "web/src/features/files/FileList.test.tsx"),
            ),
            "",
        ),
        ((("M", "web/src/components/ui/button.tsx"), ("M", "web/src/styles/globals.css")), ""),
        ((("M", "web/src/lib/api.ts"), ("A", "web/e2e/upload-retry.spec.ts")), ""),
    ],
    ids=[
        "backend-service-fix-with-new-test",
        "backend-router-and-repository",
        "new-backend-module",
        "new-integration-test",
        "component-fix-with-new-vitest",
        "ui-component-and-css",
        "lib-fix-with-new-e2e",
    ],
)
def test_ac1_ac2_realistic_fixes_inside_the_allowlist_are_pushed(
    cfg: Config, tmp_path: Path, changes: tuple[tuple[str, str], ...], patch: str
) -> None:
    """The allowlist must leave room for the fixes the spec intends: app code and new tests."""
    host = make_host(tmp_path, branch=BranchDiff(NEW_SHA, changes, patch, False))
    assert steward(cfg, host) == 0 and pushed(host)
    assert "label #7 needs-human" not in host.calls
    (allowed,) = host.allowed_paths
    assert all(allowed(path) for _, path in changes)


def test_ac5_round3_the_host_refuses_paths_outside_the_allowlist(
    cfg: Config, tmp_path: Path
) -> None:
    """Second line of defence: the push itself checks every path of the commit."""
    host = make_host(tmp_path)
    steward(cfg, host)
    (allowed,) = host.allowed_paths
    for path in ("GNUmakefile", "alembic.ini", "backend/.claude/settings.json", "ruff.toml",
                 "CLAUDE.local.md", "pytest.toml", "web/src/routeTree.gen.ts",
                 "backend/tests/conftest.py", "scripts/conveyor/steward.py"):  # fmt: skip
        assert not allowed(path), path


# --------------------------------------------------------------------------------------------
# AC6. After a Steward push, the review stage (DRO-75) re-runs the verdicts on the new HEAD.
def test_ac6_the_new_head_is_reviewed_again(cfg: Config, tmp_path: Path) -> None:
    first = make_host(tmp_path)
    assert conveyor_pass(cfg, first)[0] == 0 and pushed(first)
    # Next pass: GitHub now shows the Steward's commit as HEAD, with only merge-policy on it.
    after = agent_pull(
        red=None, sha=NEW_SHA, labels=frozenset({"fix-round-1"}), statuses={"merge-policy": POLICY}
    )
    second = make_host(tmp_path, pulls=[after], roles={"qa": verdict(), "reviewer": verdict()})
    conveyor_pass(cfg, second)
    roles = [c for c in second.calls if c.startswith("role ")]
    assert {"role qa", "role reviewer", "role security"} <= set(roles)
    assert all(c.endswith(NEW_SHA[:1]) for c in second.calls if c.startswith("pr_worktree"))
    assert "steward" not in second.calls
    assert not any(c.startswith(f"ff {LOCAL}") for c in second.calls)
