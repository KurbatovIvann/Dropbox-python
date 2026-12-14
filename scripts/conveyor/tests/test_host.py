"""The real host with a fake `claude` and a fake `gh` on disk: no network."""

import json
import stat
import subprocess
from pathlib import Path

import pytest

from conveyor.config import Config
from conveyor.host import LocalHost, Session, parse_session


def script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


@pytest.mark.parametrize(
    ("code", "data", "outcome"),
    [
        (0, {"subtype": "success", "is_error": False, "num_turns": 3, "result": "NONE"}, "success"),
        (1, {"subtype": "error_max_turns", "num_turns": 9}, "max_turns"),
        (1, {"subtype": "error_during_execution"}, "failure"),
        (0, {"subtype": "success", "is_error": True}, "failure"),
        (1, None, "failure"),
    ],
)
def test_parse_session(code: int, data: object, outcome: str) -> None:
    stdout = json.dumps(data) if data is not None else "not json"
    assert parse_session(code, stdout).outcome == outcome


def test_runs_claude_with_explicit_flags(tmp_path: Path) -> None:
    args_file = tmp_path / "args"
    claude = script(
        tmp_path / "claude",
        f'printf "%s\\n" "$@" > {args_file}\n'
        'echo \'{"subtype": "success", "is_error": false, "num_turns": 4, '
        '"session_id": "abc", "result": "NONE"}\'\n',
    )
    session = Session("qa", "do DRO-1", tmp_path, ("Read", "Bash(make:*)"), 7, 30)
    result = LocalHost(Config(claude_bin=claude)).run_session(session)
    assert (result.outcome, result.session_id, result.turns) == ("success", "abc", 4)
    assert result.text == "NONE"
    args = args_file.read_text().splitlines()
    assert args[:4] == ["-p", "do DRO-1", "--agent", "qa"]
    assert args[args.index("--max-turns") + 1] == "7"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert "--dangerously-skip-permissions" not in args
    assert args[args.index("--allowedTools") + 1] == "Read,Bash(make:*)"


def test_timeout_kills_the_session(tmp_path: Path) -> None:
    claude = script(tmp_path / "claude", "sleep 30\n")
    session = Session("implementer", "x", tmp_path, ("Read",), 5, 1)
    result = LocalHost(Config(claude_bin=claude)).run_session(session)
    assert result.outcome == "timeout"


def test_missing_claude_is_a_failure(tmp_path: Path) -> None:
    session = Session("implementer", "x", tmp_path, ("Read",), 5, 5)
    result = LocalHost(Config(claude_bin=str(tmp_path / "nope"))).run_session(session)
    assert result.outcome == "failure"


@pytest.mark.parametrize(
    ("stdout", "code", "paused"),
    [("false\n", 0, False), ("true\n", 0, True), ("FALSE", 0, False), ("", 1, True)],
)
def test_paused_variable_fails_closed(
    monkeypatch: pytest.MonkeyPatch, stdout: str, code: int, paused: bool
) -> None:
    def fake_run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert list(args[:2]) == ["gh", "api"]
        return subprocess.CompletedProcess(args, code, stdout, "HTTP 404")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert LocalHost(Config()).paused_variable() is paused


def test_pull_request_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def fake_run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(args[2])
        return subprocess.CompletedProcess(args, 0, "https://github.com/o/r/pull/3\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    host = LocalHost(Config(repo="o/r", pr_wait_s=0))
    assert host.pull_request_url("dro-1-x") == "https://github.com/o/r/pull/3"
    assert seen == ["repos/o/r/pulls?state=all&head=o:dro-1-x"]


def test_no_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda args, **_: subprocess.CompletedProcess(args, 0, "\n", "")
    )
    assert LocalHost(Config(repo="o/r", pr_wait_s=0)).pull_request_url("b") is None


def test_worktree_refuses_existing_dir(tmp_path: Path) -> None:
    (tmp_path / "dro-1-x").mkdir()
    with pytest.raises(Exception, match="already exists"):
        LocalHost(Config(worktree_dir=tmp_path)).create_worktree("dro-1-x")


def git(*args: str) -> str:
    cfg = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "init.defaultBranch=main"]
    proc = subprocess.run(  # noqa: S603 - test-only, fixed argv
        ["git", *cfg, *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def test_worktree_on_a_real_repo(tmp_path: Path) -> None:
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    git("init", "-q", str(origin))
    git("-C", str(origin), "commit", "-q", "--allow-empty", "-m", "x")
    git("clone", "-q", str(origin), str(clone))
    host = LocalHost(Config(repo_dir=clone, worktree_dir=tmp_path / "wt"))
    path = host.create_worktree("dro-1-x")
    assert git("-C", str(path), "branch", "--show-current").strip() == "dro-1-x"
