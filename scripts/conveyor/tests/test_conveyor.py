"""One conveyor pass against a fake host."""

import json
from pathlib import Path

import pytest

from conveyor.config import PICK_TOOLS, PICK_TOOLS_READ_ONLY, REPORT_TOOLS, Config
from conveyor.conveyor import Conveyor
from conveyor.host import HostError, SessionResult
from conveyor.state import RunLog

from .fakes import FakeHost, ok


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", worktree_dir=tmp_path / "wt", repo_dir=tmp_path)


def run(cfg: Config, host: FakeHost, dry_run: bool = False) -> list[str]:
    lines: list[str] = []
    code = Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(dry_run)
    return [*lines, f"exit {code}"]


def events(cfg: Config) -> list[str]:
    path = RunLog(cfg.state_dir).path
    if not path.exists():
        return []
    return [json.loads(line)["event"] for line in path.read_text().splitlines()]


def test_claims_then_implements_in_a_worktree(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    out = run(cfg, host)
    assert host.calls == [
        "pick",
        "worktree dro-12-add-download",
        "implement",
        "pr dro-12-add-download",
    ]
    pick, implement = host.sessions
    assert pick.tools == PICK_TOOLS and pick.agent == "implementer"
    assert "**Claim · Implementer** · branch <branch>" in pick.prompt
    assert implement.cwd == tmp_path / "dro-12-add-download"
    assert "DRO-12" in implement.prompt and "Do not claim it again" in implement.prompt
    assert implement.max_turns == cfg.max_turns and implement.timeout_s == cfg.timeout_s
    assert events(cfg) == [
        "session_start",
        "session_end",
        "claimed",
        "session_start",
        "session_end",
        "outcome",
    ]
    assert out[-1] == "exit 0"


def test_nothing_eligible(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pick=ok("Two issues are In Progress.\nNONE"))
    assert run(cfg, host)[-2:] == ["nothing to claim", "exit 0"]
    assert host.calls == ["pick"]


def test_garbage_answer_stops_the_pass(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pick=ok("I took DRO-12, see you"))
    out = run(cfg, host)
    assert "invalid answer" in out[0] and out[-1] == "exit 1"
    assert host.calls == ["pick"]
    assert events(cfg)[-1] == "pick_invalid"


@pytest.mark.parametrize("paused", [[True], [False, True]])
def test_kill_switch(cfg: Config, tmp_path: Path, paused: list[bool]) -> None:
    host = FakeHost(tmp_path, paused=paused)
    out = run(cfg, host)
    assert any("paused" in line for line in out) and out[-1] == "exit 0"
    assert "implement" not in host.calls and not any(c.startswith("worktree") for c in host.calls)
    assert events(cfg)[-1] == "paused"


def test_dry_run_is_read_only_and_writes_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    out = run(cfg, host, dry_run=True)
    assert out == ["would claim DRO-12 on branch dro-12-add-download", "exit 0"]
    assert host.calls == ["pick"]
    assert host.sessions[0].tools == PICK_TOOLS_READ_ONLY
    assert "change nothing in Linear" in host.sessions[0].prompt
    assert not cfg.state_dir.exists()


def test_paused_dry_run_writes_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, paused=[True])
    assert "paused" in run(cfg, host, dry_run=True)[0]
    assert host.calls == [] and not cfg.state_dir.exists()


@pytest.mark.parametrize(
    "result",
    [
        SessionResult("failure", "exit 1: error_during_execution"),
        SessionResult("timeout", "killed after 10 s"),
        SessionResult("max_turns", "hit --max-turns after 200 turns"),
        SessionResult("success", "session finished"),
    ],
)
def test_no_pr_means_needs_human(cfg: Config, tmp_path: Path, result: SessionResult) -> None:
    host = FakeHost(tmp_path, implement=result, pr=None)
    assert run(cfg, host)[-1] == "exit 1"
    assert host.calls[-1] == "report"
    report = host.sessions[-1]
    assert report.tools == REPORT_TOOLS
    assert "add the label needs-human" in report.prompt
    assert "**Handoff · Implementer** · needs-human" in report.prompt
    assert result.detail in report.prompt and "Question:" in report.prompt
    assert events(cfg)[-1] == "needs_human"


def test_report_session_failure_is_logged(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pr=None, report=SessionResult("timeout", "killed"))
    assert run(cfg, host)[-1] == "exit 1"
    assert events(cfg)[-1] == "needs_human_failed"


def test_pr_opened_despite_failure_is_left_alone(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, implement=SessionResult("timeout", "killed after 10 s"))
    assert run(cfg, host)[-1] == "exit 0"
    assert "report" not in host.calls


def test_worktree_failure_means_needs_human(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, worktree_error=HostError("git worktree: exists"))
    assert run(cfg, host)[-1] == "exit 1"
    assert host.calls == ["pick", "worktree dro-12-add-download", "report"]


@pytest.mark.parametrize(("used", "runs"), [(4, True), (5, False), (6, False)])
def test_daily_cap_needs_room_for_two_sessions(
    cfg: Config, tmp_path: Path, used: int, runs: bool
) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(used):
        log.write("session_start", stage="pick")
    host = FakeHost(tmp_path)
    out = run(cfg, host)
    assert ("pick" in host.calls) is runs
    if not runs:
        assert "daily session cap" in out[0]
