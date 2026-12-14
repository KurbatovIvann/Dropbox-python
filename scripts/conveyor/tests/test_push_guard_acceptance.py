"""DRO-90 acceptance tests (QA, ADR-010): written from the spec, real temporary git repos.

Done when: "Conveyor push_branch refuses any commit touching `.github/`". Every branch below has a
valid `Agent-PR: open` trailer on its tip, so only the `.github/` rule can refuse it; a refused
branch must not reach the remote at all and no private ref may be left behind.
"""

from pathlib import Path

import pytest

from conveyor.host import HostError, LocalHost

from .test_host import git, host_for

TIP = "feat: x\n\nAgent-PR: open"


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """The owner's checkout: a clone of a local bare `origin` with one commit on main."""
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    git("init", "-q", "--bare", str(origin))
    git("clone", "-q", str(origin), str(clone))
    git("config", "user.name", "QA", cwd=clone)
    git("config", "user.email", "qa@example.test", cwd=clone)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=clone)
    git("push", "-q", "origin", "main", cwd=clone)
    return clone


@pytest.fixture
def agent_home(tmp_path: Path, clone: Path) -> Path:
    """The session user's home with its own clone at ~/conveyor/repo."""
    home = tmp_path / "agent"
    repo = home / "conveyor" / "repo"
    git("clone", "-q", str(tmp_path / "origin"), str(repo))
    git("config", "user.name", "Session QA", cwd=repo)
    git("config", "user.email", "session-qa@example.test", cwd=repo)
    return home


def write(path: Path, name: str, text: str) -> None:
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def commit(path: Path, message: str) -> None:
    git("add", "-A", cwd=path)
    git("commit", "-q", "--allow-empty", "-m", message, cwd=path)


def start(clone: Path, tmp_path: Path, branch: str = "dro-1-x") -> tuple[LocalHost, Path]:
    host = host_for(clone, tmp_path)
    return host, host.create_worktree(branch)


def assert_refused(host: LocalHost, path: Path, tmp_path: Path, clone: Path, branch: str) -> str:
    with pytest.raises(HostError, match="may not push") as exc:
        host.push_branch(path, branch)
    assert f"refs/heads/{branch}" not in git("ls-remote", str(tmp_path / "origin"))
    assert git("for-each-ref", "refs/conveyor", cwd=clone).strip() == ""
    return exc.value.detail


def assert_pushed(host: LocalHost, path: Path, tmp_path: Path, clone: Path, branch: str) -> None:
    host.push_branch(path, branch)
    assert f"refs/heads/{branch}" in git("ls-remote", str(tmp_path / "origin"))
    assert git("for-each-ref", "refs/conveyor", cwd=clone).strip() == ""


def seed_main_workflow(clone: Path) -> None:
    """main already has .github/workflows/ci.yml (as the real repository does)."""
    write(clone, ".github/workflows/ci.yml", "on: pull_request\n")
    commit(clone, "ci")
    git("push", "-q", "origin", "main", cwd=clone)


@pytest.mark.parametrize(
    "name",
    [
        ".github/workflows/evil.yml",
        ".github/CODEOWNERS",
        ".github/actions/x/action.yml",
        ".github/dependabot.yml",
    ],
)
def test_adding_any_file_under_github_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path, name: str
) -> None:
    host, path = start(clone, tmp_path)
    write(path, name, "x")
    commit(path, TIP)
    assert name in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_changing_an_existing_workflow_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    seed_main_workflow(clone)
    host, path = start(clone, tmp_path)
    write(path, ".github/workflows/ci.yml", "on: push\n")
    commit(path, TIP)
    assert ".github/workflows/ci.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_deleting_a_workflow_is_refused(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    seed_main_workflow(clone)
    host, path = start(clone, tmp_path)
    git("rm", "-q", ".github/workflows/ci.yml", cwd=path)
    commit(path, TIP)
    assert ".github/workflows/ci.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_chmod_of_a_workflow_is_refused(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    seed_main_workflow(clone)
    host, path = start(clone, tmp_path)
    git("update-index", "--chmod=+x", ".github/workflows/ci.yml", cwd=path)
    git("commit", "-q", "-m", TIP, cwd=path)
    assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_rename_out_of_github_is_refused(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    seed_main_workflow(clone)
    host, path = start(clone, tmp_path)
    git("mv", ".github/workflows/ci.yml", "ci.yml", cwd=path)
    commit(path, TIP)
    assert ".github/workflows/ci.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_rename_into_github_is_refused(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    host, path = start(clone, tmp_path)
    write(path, "evil.yml", "on: push\n" * 20)
    commit(path, "stage")
    (path / ".github" / "workflows").mkdir(parents=True)
    git("mv", "evil.yml", ".github/workflows/evil.yml", cwd=path)
    commit(path, TIP)
    assert ".github/workflows/evil.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_add_then_remove_in_later_commit_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    """The branch's net diff is clean, but an intermediate commit carries a workflow."""
    host, path = start(clone, tmp_path)
    write(path, ".github/workflows/evil.yml", "on: push\n")
    commit(path, "add")
    git("rm", "-q", "-r", ".github", cwd=path)
    write(path, "app.py", "x = 1\n")
    commit(path, TIP)
    assert ".github/workflows/evil.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_merge_of_a_side_branch_bringing_a_workflow_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    host, path = start(clone, tmp_path)
    git("checkout", "-q", "-b", "side", cwd=path)
    write(path, ".github/workflows/evil.yml", "on: push\n")
    commit(path, "side")
    git("checkout", "-q", "dro-1-x", cwd=path)
    write(path, "app.py", "x = 1\n")
    commit(path, "work")
    git("merge", "-q", "--no-ff", "-m", TIP, "side", cwd=path)
    assert ".github/workflows/evil.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_evil_merge_adding_a_workflow_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    """A merge commit whose tree adds .github/ that neither parent has."""
    host, path = start(clone, tmp_path)
    git("checkout", "-q", "-b", "side", cwd=path)
    write(path, "b.py", "b\n")
    commit(path, "side")
    git("checkout", "-q", "dro-1-x", cwd=path)
    write(path, "a.py", "a\n")
    commit(path, "work")
    git("merge", "-q", "--no-ff", "--no-commit", "side", cwd=path)
    write(path, ".github/workflows/evil.yml", "on: push\n")
    git("add", "-A", cwd=path)
    git("commit", "-q", "-m", TIP, cwd=path)
    assert ".github/workflows/evil.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_orphan_history_with_a_workflow_is_refused(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    host, path = start(clone, tmp_path)
    git("checkout", "-q", "--orphan", "tmp", cwd=path)
    write(path, ".github/workflows/evil.yml", "on: push\n")
    commit(path, TIP)
    git("branch", "-q", "-f", "dro-1-x", "tmp", cwd=path)
    git("checkout", "-q", "dro-1-x", cwd=path)
    assert ".github/workflows/evil.yml" in assert_refused(host, path, tmp_path, clone, "dro-1-x")


def test_a_github_symlink_is_refused(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    host, path = start(clone, tmp_path)
    write(path, "wf/workflows/evil.yml", "on: push\n")
    (path / ".github").symlink_to("wf")
    commit(path, TIP)
    assert_refused(host, path, tmp_path, clone, "dro-1-x")


@pytest.mark.parametrize(
    "name",
    [".githubfoo/x.yml", ".github-old/workflows/x.yml", "docs/.github/workflows/x.yml", "github/x"],
)
def test_lookalike_paths_are_pushed(
    clone: Path, agent_home: Path, tmp_path: Path, name: str
) -> None:
    host, path = start(clone, tmp_path)
    write(path, name, "x")
    commit(path, TIP)
    assert_pushed(host, path, tmp_path, clone, "dro-1-x")


def test_ordinary_branch_on_a_repo_with_workflows_is_pushed(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    seed_main_workflow(clone)
    host, path = start(clone, tmp_path)
    write(path, "backend/app.py", "x = 1\n")
    commit(path, "one")
    write(path, "backend/app.py", "x = 2\n")
    commit(path, TIP)
    assert_pushed(host, path, tmp_path, clone, "dro-1-x")


def test_refusal_names_the_rule_not_the_command_output(
    clone: Path, agent_home: Path, tmp_path: Path
) -> None:
    """The message may reach Linear: fixed wording; the session-controlled path stays in detail."""
    host, path = start(clone, tmp_path)
    write(path, ".github/workflows/$(touch pwned).yml", "x")
    commit(path, TIP)
    with pytest.raises(HostError) as exc:
        host.push_branch(path, "dro-1-x")
    assert "pwned" not in str(exc.value)
    assert "pwned" in exc.value.detail
    assert not (clone / "pwned").exists()


def test_unreachable_main_fails_closed(clone: Path, agent_home: Path, tmp_path: Path) -> None:
    """If main cannot be read, the guard cannot tell what is new: nothing is pushed."""
    host, path = start(clone, tmp_path)
    write(path, "app.py", "x\n")
    commit(path, TIP)
    origin = tmp_path / "origin"
    git("update-ref", "-d", "refs/heads/main", cwd=origin)
    with pytest.raises(HostError):
        host.push_branch(path, "dro-1-x")
    assert "refs/heads/dro-1-x" not in git("ls-remote", str(origin))
