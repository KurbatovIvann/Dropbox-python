"""The real host's review-stage methods (DRO-75): real temporary git repos, a fake `gh` and a
fake `sudo` that runs the session user's commands as the test's own user (as test_host)."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from conveyor.config import Config
from conveyor.errors import HostError
from conveyor.host import LocalHost
from conveyor.review import is_test_path
from conveyor.sandbox import locked_settings

from .fakes import pull
from .test_host import git, host_for

BRANCH = "dro-80-download"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A clone of a local `origin` with one commit on main (as test_host's `clone`)."""
    origin, repo = tmp_path / "origin", tmp_path / "clone"
    git("init", "-q", "--bare", str(origin))
    git("clone", "-q", str(origin), str(repo))
    git("config", "user.name", "Conveyor Test", cwd=repo)
    git("config", "user.email", "conveyor@example.test", cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    # The session user's own clone, at ~/conveyor/repo (as the setup script leaves it).
    agent = tmp_path / "agent" / "conveyor" / "repo"
    git("clone", "-q", str(origin), str(agent))
    git("config", "user.name", "Session Test", cwd=agent)
    git("config", "user.email", "session@example.test", cwd=agent)
    return repo


@pytest.fixture
def pr_head(repo: Path) -> str:
    """The PR branch on `origin`, one commit ahead of main."""
    git("switch", "-q", "-c", BRANCH, cwd=repo)
    (repo / "app.py").write_text("x = 1\n")
    git("add", "app.py", cwd=repo)
    git("commit", "-q", "-m", "feat: download", cwd=repo)
    git("push", "-q", "origin", BRANCH, cwd=repo)
    git("switch", "-q", "main", cwd=repo)
    return git("rev-parse", BRANCH, cwd=repo).strip()


def qa_commit(worktree: Path, path: str, body: str = "def test_x():\n    pass\n") -> None:
    target = worktree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body)
    git("add", path, cwd=worktree)
    git("commit", "-q", "-m", "test: acceptance", cwd=worktree)


def remote_head(repo: Path) -> str:
    return git("ls-remote", "origin", f"refs/heads/{BRANCH}", cwd=repo).split()[0]


def test_pr_worktree_is_fresh_at_the_head(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    path = host.pr_worktree(BRANCH, pr_head, "review")
    assert git("rev-parse", "HEAD", cwd=path).strip() == pr_head
    assert git("branch", "--show-current", cwd=path).strip() == f"conveyor/review/{BRANCH}"
    assert git("rev-parse", "origin/main", cwd=path).strip()  # base for the diff
    (path / "scratch.txt").write_text("left over by the last session")
    again = host.pr_worktree(BRANCH, pr_head, "review")
    assert again == path and not (path / "scratch.txt").exists()
    host.remove_worktree(path)
    assert not path.exists()
    agent_clone = tmp_path / "agent" / "conveyor" / "repo"
    assert str(path) not in git("worktree", "list", cwd=agent_clone)
    # The owner's checkout is never touched: worktrees live in the session user's clone.
    assert git("worktree", "list", cwd=repo).count("\n") == 1


def test_pr_worktree_refuses_an_unknown_head(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    with pytest.raises(HostError, match="worktree"):
        host.pr_worktree(BRANCH, "f" * 40, "qa")
    with pytest.raises(HostError, match="bad sha"):
        host.pr_worktree(BRANCH, pr_head, "../x")


def test_remove_worktree_stays_in_the_review_dir(repo: Path, tmp_path: Path) -> None:
    host = host_for(repo, tmp_path)
    precious = tmp_path / "precious"
    precious.mkdir()
    with pytest.raises(HostError, match="outside"):
        host.remove_worktree(precious)
    review = tmp_path / "agent" / "conveyor" / "worktrees" / "review"
    review.mkdir(parents=True)
    with pytest.raises(HostError, match="outside"):
        host.remove_worktree(review / "../../precious")
    (precious / "keep").write_text("x")
    (review / "qa-dro-1-x").symlink_to(precious)
    host.remove_worktree(review / "qa-dro-1-x")
    assert (precious / "keep").exists() and not os.path.lexists(review / "qa-dro-1-x")


def test_qa_tests_are_pushed_fast_forward(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    path = host.pr_worktree(BRANCH, pr_head, "qa")
    local = f"conveyor/qa/{BRANCH}"
    assert host.push_fast_forward(local, BRANCH, pr_head, is_test_path) is None  # no commits
    qa_commit(path, "backend/tests/test_download.py")
    new = host.push_fast_forward(local, BRANCH, pr_head, is_test_path)
    assert new == git("rev-parse", "HEAD", cwd=path).strip() == remote_head(repo)


@pytest.mark.parametrize("path", ["backend/dbx/api/files.py", ".github/workflows/ci.yml"])
def test_qa_push_refuses_non_test_paths(
    repo: Path, tmp_path: Path, pr_head: str, path: str
) -> None:
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    qa_commit(worktree, "backend/tests/test_ok.py")
    qa_commit(worktree, path)
    with pytest.raises(HostError, match="may not change"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)
    assert remote_head(repo) == pr_head


def test_qa_push_refuses_symlinks(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    (worktree / "backend" / "tests").mkdir(parents=True)
    (worktree / "backend" / "tests" / "link.py").symlink_to("/etc/passwd")
    git("add", "backend/tests/link.py", cwd=worktree)
    git("commit", "-q", "-m", "test: link", cwd=worktree)
    with pytest.raises(HostError, match="symlink"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)


def test_qa_push_checks_every_commit(repo: Path, tmp_path: Path, pr_head: str) -> None:
    """A non-test change undone by a later commit is still refused (review of #48)."""
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    qa_commit(worktree, "backend/dbx/evil.py")
    git("rm", "-q", "backend/dbx/evil.py", cwd=worktree)
    git("commit", "-q", "-m", "undo", cwd=worktree)
    with pytest.raises(HostError, match="may not change"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)


def test_qa_push_refuses_merge_commits(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    git("switch", "-q", "-c", "side", cwd=worktree)
    qa_commit(worktree, "backend/tests/test_a.py")
    git("switch", "-q", f"conveyor/qa/{BRANCH}", cwd=worktree)
    qa_commit(worktree, "backend/tests/test_b.py")
    git("merge", "-q", "--no-edit", "side", cwd=worktree)
    with pytest.raises(HostError, match="merge commit"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)


def test_qa_push_refuses_rewritten_history(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    git("reset", "-q", "--hard", "HEAD~1", cwd=worktree)  # drops the author's commit
    qa_commit(worktree, "backend/tests/test_x.py")
    with pytest.raises(HostError, match="do not build on"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)
    assert remote_head(repo) == pr_head


def test_qa_push_never_forces_over_a_moved_branch(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    worktree = host.pr_worktree(BRANCH, pr_head, "qa")
    qa_commit(worktree, "backend/tests/test_x.py")
    # Meanwhile someone else pushes to the PR branch.
    git("switch", "-q", BRANCH, cwd=repo)
    git("commit", "-q", "--allow-empty", "-m", "fix: other", cwd=repo)
    git("push", "-q", "origin", BRANCH, cwd=repo)
    moved = remote_head(repo)
    with pytest.raises(HostError, match="failed"):
        host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)
    assert remote_head(repo) == moved


def fake_gh(monkeypatch: pytest.MonkeyPatch, answers: dict[str, object]) -> list[list[str]]:
    """`gh api <path>` answers by path prefix; every call is recorded."""
    seen: list[list[str]] = []

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(list(args))
        target = next((a for a in args[2:] if not a.startswith("-")), "")
        for prefix, answer in answers.items():
            if target.startswith(prefix) or (prefix == "graphql" and "graphql" in args):
                return subprocess.CompletedProcess(args, 0, json.dumps(answer), "")
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", run)
    return seen


def test_agent_pulls_reads_heads_and_statuses(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = "d" * 40
    item = {
        "number": 4,
        "node_id": "PR_4",
        "state": "open",
        "draft": True,
        "labels": [],
        "base": {"ref": "main"},
        "head": {"ref": "dro-4-x", "sha": sha, "repo": {"full_name": "o/r"}},
    }
    status = {"context": "qa", "state": "success", "creator": {"login": "bot"}}
    seen = fake_gh(
        monkeypatch,
        {"repos/o/r/pulls/4/files": [{"filename": ".github/workflows/x.yml"}],
         "repos/o/r/pulls": [item, {**item, "number": 5, "head": None}],
         f"repos/o/r/commits/{sha}/statuses": [status]},
    )  # fmt: skip
    pulls = LocalHost(Config(repo="o/r")).github.agent_pulls()
    assert [(p.number, p.statuses["qa"].state) for p in pulls] == [(4, "success")]
    assert pulls[0].files == (".github/workflows/x.yml",)
    assert seen[0][2] == "repos/o/r/pulls?state=open&base=main&per_page=100&page=1"


def test_statuses_are_read_past_the_first_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day of re-posted verdicts can push the oldest past 100 statuses (review of #48)."""
    sha = "d" * 40
    item = {
        "number": 4, "node_id": "PR_4", "state": "open", "draft": True, "labels": [],
        "base": {"ref": "main"},
        "head": {"ref": "dro-4-x", "sha": sha, "repo": {"full_name": "o/r"}},
    }  # fmt: skip
    noise = [{"context": "Vercel", "state": "pending", "creator": {"login": "v"}}] * 100
    qa = {"context": "qa", "state": "success", "creator": {"login": "bot"}}

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        path = args[2]
        if "/statuses" in path:
            answer: object = noise if path.endswith("page=1") else [qa]
        elif "/files" in path:
            answer = [{"filename": "a.py"}]
        else:
            answer = [item]
        return subprocess.CompletedProcess(args, 0, json.dumps(answer), "")

    monkeypatch.setattr(subprocess, "run", run)
    pulls = LocalHost(Config(repo="o/r")).github.agent_pulls()
    assert pulls[0].statuses["qa"].state == "success"


def test_dispatch_status_uses_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = fake_gh(monkeypatch, {})
    host = LocalHost(Config(repo="o/r"))
    host.github.dispatch_status("e" * 40, "ai-review", "failure", "2 Important findings")
    argv = seen[0]
    assert argv[:5] == ["gh", "api", "-X", "POST", "repos/o/r/dispatches"]
    assert "event_type=agent-status" in argv and "client_payload[context]=ai-review" in argv
    assert "client_payload[description]=2 Important findings" in argv
    for bad in (
        ("e" * 40, "merge-policy", "success", "x"),
        ("e" * 40, "qa", "pending", "x"),
        ("e" * 39, "qa", "success", "x"),
        ("e" * 40, "qa", "success", "x" * 141),
    ):
        with pytest.raises(HostError):
            host.github.dispatch_status(*bad)
    assert len(seen) == 1


def test_mark_ready_and_label(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = fake_gh(monkeypatch, {"graphql": {"data": {}}})
    host = LocalHost(Config(repo="o/r"))
    host.github.add_label(7, "preview")
    host.github.mark_ready(pull())
    assert seen[0] == ["gh", "api", "-X", "POST", "repos/o/r/issues/7/labels", "-f",
                       "labels[]=preview"]  # fmt: skip
    assert "graphql" in seen[1] and "id=PR_node" in seen[1]
    assert any("markPullRequestReadyForReview" in a for a in seen[1])
    with pytest.raises(HostError):
        host.github.mark_ready(pull().__class__(**{**pull().__dict__, "node_id": "x) { evil }"}))


def test_wait_preview_needs_vercel_success_and_its_link(monkeypatch: pytest.MonkeyPatch) -> None:
    pr = pull()
    link = "https://dropbox-python-git-dro-80-download-showzy-c541f85e.vercel.app"
    comment = {"user": {"login": "vercel[bot]"}, "body": f"| [Preview]({link}) | x |"}
    spoof = {"user": {"login": "mallory"}, "body": "[Preview](https://evil.vercel.app)"}
    ok_status = {"context": "Vercel", "state": "success", "creator": {"login": "vercel[bot]"}}
    host = LocalHost(Config(repo="o/r", preview_wait_s=0))
    fake_gh(
        monkeypatch,
        {f"repos/o/r/commits/{pr.sha}/statuses": [ok_status],
         "repos/o/r/issues/7/comments": [comment, spoof]},
    )  # fmt: skip
    assert host.github.wait_preview(pr) == link
    building = {**ok_status, "state": "pending"}
    fake_gh(
        monkeypatch,
        {f"repos/o/r/commits/{pr.sha}/statuses": [building],
         "repos/o/r/issues/7/comments": [comment]},
    )  # fmt: skip
    assert host.github.wait_preview(pr) is None
    fake_gh(
        monkeypatch,
        {f"repos/o/r/commits/{pr.sha}/statuses": [ok_status],
         "repos/o/r/issues/7/comments": [spoof]},
    )  # fmt: skip
    assert host.github.wait_preview(pr) is None


def test_preview_host_is_the_only_extra_sandbox_domain(tmp_path: Path) -> None:
    plain = json.loads(locked_settings(tmp_path, tmp_path / "s"))
    qa = json.loads(locked_settings(tmp_path, tmp_path / "s", (), (), ("x.vercel.app",)))
    extra = set(qa["sandbox"]["network"]["allowedDomains"]) - set(
        plain["sandbox"]["network"]["allowedDomains"]
    )
    assert extra == {"x.vercel.app"}


def test_a_review_does_not_trip_the_trust_latch(repo: Path, tmp_path: Path, pr_head: str) -> None:
    host = host_for(repo, tmp_path)
    before = host.git_fingerprint()
    path = host.pr_worktree(BRANCH, pr_head, "qa")
    qa_commit(path, "backend/tests/test_x.py")
    host.push_fast_forward(f"conveyor/qa/{BRANCH}", BRANCH, pr_head, is_test_path)
    host.remove_worktree(path)
    assert host.git_fingerprint() == before
