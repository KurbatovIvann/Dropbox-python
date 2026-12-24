"""DRO-74 acceptance tests (QA, ADR-010): written from the spec, against fakes, no network.

Adapted by the Implementer in fix round 1 to the read-only pick + claim split and the separate
pick budget (review of PR #44); the checks themselves are QA's."""

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

import conveyor.__main__ as cli
from conveyor.config import SAFE_PERMISSION_MODES, Config, ConfigError
from conveyor.conveyor import Conveyor
from conveyor.host import LocalHost
from conveyor.sessions import Session, SessionResult
from conveyor.state import RunLog, single_run

from .fakes import FakeHost


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


def run(cfg: Config, host: FakeHost, dry_run: bool = False) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(dry_run)
    return code, lines


def records(cfg: Config) -> list[dict[str, object]]:
    path = RunLog(cfg.state_dir).path
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# Given AGENTS_PAUSED, When the conveyor runs, Then it exits without any write and logs why.
def test_paused_at_start_starts_no_session_at_all(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, paused=[True])
    code, out = run(cfg, host)
    assert code == 0
    assert host.calls == [] and host.sessions == []
    assert any("AGENTS_PAUSED" in line for line in out)
    assert [r["event"] for r in records(cfg)] == ["paused"]
    assert "AGENTS_PAUSED" in str(records(cfg)[0]["reason"])


def test_missing_gh_binary_means_paused(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_gh(*_: object, **__: object) -> None:
        raise FileNotFoundError("gh")

    monkeypatch.setattr(subprocess, "run", no_gh)
    assert LocalHost(Config()).github.paused_variable() is True


@pytest.mark.parametrize("value", ["", "0", "no", "paused", "true"])
def test_any_value_but_false_means_paused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda args, **_: subprocess.CompletedProcess(args, 0, value, "")
    )
    assert LocalHost(Config()).github.paused_variable() is True


# Given the session ends, Then the outcome is in the run log and, without a PR, needs-human.
@pytest.mark.parametrize("outcome", ["success", "failure", "timeout", "max_turns"])
def test_every_outcome_is_recorded(cfg: Config, tmp_path: Path, outcome: str) -> None:
    host = FakeHost(tmp_path, implement=SessionResult(outcome, f"ended: {outcome}"), pr=None)
    code, _ = run(cfg, host)
    assert code == 1
    recorded = [r for r in records(cfg) if r["event"] == "outcome"]
    assert recorded == [recorded[0]] and recorded[0]["outcome"] == outcome
    assert recorded[0]["issue"] == "DRO-12" and recorded[0]["pr"] is None
    assert host.calls.count("report") == 1  # exactly one needs-human comment


# Safeguard: the daily session cap.
def test_report_session_counts_against_the_cap(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, pr=None))
    log = RunLog(cfg.state_dir)
    assert log.sessions_today(("claim", "implement", "report")) == 3
    assert log.sessions_today(("pick",)) == 1


def test_dry_run_respects_the_cap_and_does_not_consume_it(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(cfg.daily_pick_cap):
        log.write("session_start", stage="pick")
    host = FakeHost(tmp_path)
    code, out = run(cfg, host, dry_run=True)
    assert code == 0 and host.calls == [] and "daily pick cap" in out[0]
    before = log.path.read_text()
    run(cfg, FakeHost(tmp_path), dry_run=True)
    assert log.path.read_text() == before


def test_one_claim_per_pass(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    run(cfg, host)
    assert host.calls.count("pick") == 1 and host.calls.count("claim") == 1
    assert host.calls.count("implement") == 1


# A second conveyor process started while one runs exits at once (lock file).
def test_second_process_exits_at_once(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    host = FakeHost(tmp_path)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(cli, "LocalHost", lambda _cfg: host)
    with single_run(cfg.state_dir):
        started = time.monotonic()
        code = cli.main([])
        assert time.monotonic() - started < 1
    assert code == 0 and host.calls == []
    assert "another conveyor pass" in capsys.readouterr().out


def test_lock_holds_across_processes(tmp_path: Path) -> None:
    script = (
        "import sys; from pathlib import Path; from conveyor.state import single_run, "
        "AlreadyRunningError\ntry:\n    with single_run(Path(sys.argv[1])): print('got')\n"
        "except AlreadyRunningError: print('busy')"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    with single_run(tmp_path):
        busy = subprocess.run(  # noqa: S603 - test-only, fixed argv
            [sys.executable, "-c", script, str(tmp_path)],
            env=env, capture_output=True, text=True, check=True, timeout=30,
        )  # fmt: skip
    free = subprocess.run(  # noqa: S603 - test-only, fixed argv
        [sys.executable, "-c", script, str(tmp_path)],
        env=env, capture_output=True, text=True, check=True, timeout=30,
    )  # fmt: skip
    assert busy.stdout.strip() == "busy" and free.stdout.strip() == "got"


def _sudo(tmp_path: Path) -> str:
    """Stands in for `sudo -n -u <session user> --` (DRO-87): runs the command as the test user."""
    sudo = tmp_path / "sudo"
    sudo.write_text('#!/bin/sh\nshift 4\nexec "$@"\n')
    sudo.chmod(sudo.stat().st_mode | stat.S_IEXEC)
    return str(sudo)


# Safeguard: a timeout kills the whole process group, the tools the session started included.
def test_timeout_kills_the_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    claude = tmp_path / "claude"
    claude.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {pid_file}\nwait\n")
    claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
    session = Session("implementer", "x", tmp_path, ("Read",), 5, 1)
    started = time.monotonic()
    host = LocalHost(
        Config(claude_bin=str(claude), state_dir=tmp_path / "state", sudo_bin=_sudo(tmp_path))
    )
    result = host.run_session(session)
    assert result.outcome == "timeout" and time.monotonic() - started < 10
    child = int(pid_file.read_text())
    time.sleep(0.2)
    stat_file = Path(f"/proc/{child}/stat")
    # The grandchild is dead: gone, or a zombie waiting for init to reap it. Never running.
    assert not stat_file.exists() or stat_file.read_text().rsplit(")", 1)[1].split()[0] == "Z"


# Safeguard: no session can run with bypassPermissions or --dangerously-skip-permissions.
@pytest.mark.parametrize(
    "mode", ["bypassPermissions", "BypassPermissions", "default", "plan", "auto"]
)
def test_unsafe_permission_modes_are_refused(mode: str) -> None:
    with pytest.raises(ConfigError):
        Config.from_env({"CONVEYOR_PERMISSION_MODE": mode})
    assert "bypassPermissions" not in SAFE_PERMISSION_MODES


def test_no_session_ever_skips_permissions(cfg: Config, tmp_path: Path) -> None:
    args_file = tmp_path / "args"
    claude = tmp_path / "claude"
    claude.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" >> {args_file}\necho ---- >> {args_file}\n'
        'echo \'{"subtype": "success", "is_error": false, "result": "NONE"}\'\n'
    )
    claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
    real = Config(
        claude_bin=str(claude), state_dir=cfg.state_dir, repo_dir=tmp_path, sudo_bin=_sudo(tmp_path)
    )
    host = LocalHost(real)
    for tools in (("Read",), real.implement_tools):
        host.run_session(Session("implementer", "x", tmp_path, tools, 5, 30))
    argv = args_file.read_text()
    assert "--dangerously-skip-permissions" not in argv and "bypassPermissions" not in argv
    assert argv.count("--permission-mode\ndontAsk\n") == 2
