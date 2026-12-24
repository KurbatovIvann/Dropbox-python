"""One conveyor pass against a fake host."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conveyor.config import CLAIM_TOOLS, PICK_TOOLS, REPORT_TOOLS, Config
from conveyor.conveyor import Conveyor
from conveyor.errors import FetchError, HostError
from conveyor.sessions import SessionResult
from conveyor.state import RunLog

from .fakes import FakeHost, ok

BRANCH = "dro-12-add-download"


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


def run(cfg: Config, host: FakeHost, dry_run: bool = False) -> list[str]:
    lines: list[str] = []
    code = Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(dry_run)
    return [*lines, f"exit {code}"]


def events(cfg: Config) -> list[str]:
    return [r["event"] for r in RunLog(cfg.state_dir).records()]


def test_picks_claims_implements_and_pushes(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    out = run(cfg, host)
    assert host.calls == [
        "pick",
        "claim",
        f"worktree {BRANCH}",
        "implement",
        f"push {BRANCH}",
        f"pr {BRANCH}",
    ]
    pick, claim, implement = host.sessions
    assert pick.tools == PICK_TOOLS and pick.permission_mode == "dontAsk"
    assert "change nothing" in pick.prompt
    assert claim.tools == CLAIM_TOOLS and claim.permission_mode == "dontAsk"
    assert f"**Claim · Implementer** · branch {BRANCH}" in claim.prompt
    assert "DRO-12" in claim.prompt
    assert implement.cwd == tmp_path / BRANCH
    assert "Do not claim it again" in implement.prompt and "do not push" in implement.prompt
    assert not any("gh" in t for t in implement.tools)
    assert implement.max_turns == cfg.max_turns and implement.timeout_s == cfg.timeout_s
    assert events(cfg) == [
        "trusted",
        *["session_start", "session_end", "pick_answer"],
        *["session_start", "session_end", "claimed"],
        *["session_start", "session_end", "pushed", "outcome"],
    ]
    assert out[-1] == "exit 0"


def test_nothing_eligible_then_back_off(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pick=ok("Two issues are In Progress.\nNONE"))
    assert run(cfg, host)[-2:] == ["nothing to claim", "exit 0"]
    assert host.calls == ["pick"]
    second = FakeHost(tmp_path)
    assert "backing off" in run(cfg, second)[0]
    assert second.calls == []


def test_back_off_expires(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    log.write("pick_answer", answer="none")
    old = (datetime.now(UTC) - timedelta(seconds=cfg.idle_backoff_s + 5)).isoformat()
    log.path.write_text(json.dumps({"at": old, "event": "pick_answer", "answer": "none"}) + "\n")
    host = FakeHost(tmp_path)
    run(cfg, host)
    assert host.calls[0] == "pick"


def test_garbage_pick_writes_nothing_to_linear(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pick=ok("I took DRO-12, see you"))
    out = run(cfg, host)
    assert "invalid answer" in out[0] and out[-1] == "exit 1"
    assert host.calls == ["pick"]  # read-only pick: no claim happened, nothing to orphan
    assert events(cfg)[-1] == "pick_answer"


def test_claim_skipped(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, claim=ok("Someone took it.\nSKIPPED"))
    out = run(cfg, host)
    assert "no longer eligible" in out[0] and out[-1] == "exit 0"
    assert host.calls == ["pick", "claim"]


@pytest.mark.parametrize(
    "result", [SessionResult("timeout", "killed after 600 s"), ok("I did something")]
)
def test_claim_without_answer_goes_to_a_human(
    cfg: Config, tmp_path: Path, result: SessionResult
) -> None:
    host = FakeHost(tmp_path, claim=result)
    assert run(cfg, host)[-1] == "exit 1"
    assert host.calls == ["pick", "claim", "report"]
    assert "DRO-12" in host.sessions[-1].prompt


@pytest.mark.parametrize("paused", [[True], [False, True]])
def test_kill_switch(cfg: Config, tmp_path: Path, paused: list[bool]) -> None:
    host = FakeHost(tmp_path, paused=paused)
    out = run(cfg, host)
    assert any("paused" in line for line in out) and out[-1] == "exit 0"
    assert "implement" not in host.calls and not any(c.startswith("worktree") for c in host.calls)
    assert events(cfg)[-1] == "paused"


def test_claim_paused_then_resumed_on_the_next_pass(cfg: Config, tmp_path: Path) -> None:
    first = FakeHost(tmp_path, paused=[False, False, True])
    run(cfg, first)
    assert first.calls == ["pick", "claim"]
    assert RunLog(cfg.state_dir).pending_claim() == ("DRO-12", BRANCH)
    second = FakeHost(tmp_path)
    out = run(cfg, second)
    assert out[0] == "resuming DRO-12: claimed earlier, never implemented"
    assert second.calls[:2] == [f"worktree {BRANCH}", "implement"]
    assert RunLog(cfg.state_dir).pending_claim() is None


def test_kill_switch_before_claim(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, paused=[False, True])
    out = run(cfg, host)
    assert "paused before claiming" in out[0] and host.calls == ["pick"]


def test_kill_switch_before_push_then_resume_the_push(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, paused=[False, False, False, True])
    out = run(cfg, host)
    assert "not pushed yet" in out[-2] and out[-1] == "exit 0"
    assert host.calls[-1] == "implement"
    assert RunLog(cfg.state_dir).pending_push() == ("DRO-12", BRANCH)
    later = FakeHost(tmp_path)
    out = run(cfg, later)
    assert out[0].startswith("resuming DRO-12: implemented earlier")
    assert later.calls == ["check", f"push {BRANCH}", f"pr {BRANCH}"]
    assert RunLog(cfg.state_dir).pending_push() is None
    assert RunLog(cfg.state_dir).pending_claim() is None


def test_resumed_push_skipped_when_the_claim_is_gone(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, paused=[False, False, False, True]))
    later = FakeHost(tmp_path, check=ok("GONE"))
    out = run(cfg, later)
    assert later.calls == ["check"] and "no longer stands" in out[-2]
    assert RunLog(cfg.state_dir).pending_push() is None


def test_resumed_push_waits_on_the_paused_label(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, paused=[False, False, False, True]))
    later = FakeHost(tmp_path, check=ok("PAUSED"))
    assert run(cfg, later)[-1] == "exit 0" and later.calls == ["check"]
    assert RunLog(cfg.state_dir).pending_push() == ("DRO-12", BRANCH)
    again = FakeHost(tmp_path)
    assert "backing off" in run(cfg, again)[0] and again.calls == []


def test_resumed_push_rechecks_the_kill_switch(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, paused=[False, False, False, True]))
    later = FakeHost(tmp_path, paused=[False, True])
    assert run(cfg, later)[-1] == "exit 0" and later.calls == ["check"]
    assert RunLog(cfg.state_dir).pending_push() == ("DRO-12", BRANCH)


def test_resumed_push_waits_when_the_check_fails(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, paused=[False, False, False, True]))
    later = FakeHost(tmp_path, check=ok("hmm"))
    assert run(cfg, later)[-1] == "exit 1" and later.calls == ["check"]
    assert RunLog(cfg.state_dir).pending_push() == ("DRO-12", BRANCH)


def test_skipped_claim_backs_off(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, claim=ok("SKIPPED")))
    host = FakeHost(tmp_path)
    assert "backing off" in run(cfg, host)[0] and host.calls == []


def test_changed_git_config_blocks_the_push(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, fingerprints=["trusted", "before", "after"])
    assert run(cfg, host)[-1] == "exit 1"
    assert host.calls[-1] == "report" and not any(c.startswith("push") for c in host.calls)
    assert "conveyor code changed during the session" in host.sessions[-1].prompt


def test_refused_push_means_needs_human(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, push_error=HostError("the last commit has no trailer"))
    assert run(cfg, host)[-1] == "exit 1"
    assert host.calls[-2:] == [f"push {BRANCH}", "report"]
    assert "push_refused" in events(cfg)


def test_untrusted_change_stops_the_next_pass(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, fingerprints=["aa  /r/.git/config\nbb  /r/Makefile"]))
    host = FakeHost(tmp_path, fingerprints=["aa  /r/.git/config\ncc  /r/Makefile"])
    out = run(cfg, host)
    assert "make conveyor-trust" in out[0] and out[-1] == "exit 0"
    assert "/r/Makefile" in out[0] and "/r/.git/config" not in out[0]
    assert host.calls == [] and events(cfg)[-1] == "untrusted"
    Conveyor(cfg, host, RunLog(cfg.state_dir), print).trust()
    run(cfg, host)
    assert host.calls[0] == "pick"


def test_dry_run_is_read_only_and_writes_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    out = run(cfg, host, dry_run=True)
    assert out == [f"would claim DRO-12 on branch {BRANCH}", "exit 0"]
    assert host.calls == ["pick"]
    assert host.sessions[0].tools == PICK_TOOLS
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
    assert report.tools == REPORT_TOOLS and report.permission_mode == "dontAsk"
    assert "add the label needs-human" in report.prompt
    assert "already has the label needs-human" in report.prompt  # no second handoff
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
    assert host.calls == ["pick", "claim", f"worktree {BRANCH}", "report"]


def test_worktree_failure_halts_the_conveyor_until_trust(cfg: Config, tmp_path: Path) -> None:
    """A broken or planted checkout would fail every claim: stop, not park issue after issue
    (security round 8, A4)."""
    host = FakeHost(tmp_path, worktree_error=HostError("git worktree: fifo"))
    run(cfg, host)
    host.calls.clear()
    host.worktree_error = None
    out = run(cfg, host)
    assert host.calls == [] and "halted" in out[0] and events(cfg)[-1] == "halted"
    Conveyor(cfg, host, RunLog(cfg.state_dir), print).trust()
    run(cfg, host)
    assert "implement" in host.calls


def test_unreadable_fingerprint_after_the_session_still_hands_off(
    cfg: Config, tmp_path: Path
) -> None:
    """An OSError there must not crash the pass and orphan the claim (security round 8, A5)."""
    host = FakeHost(tmp_path)
    calls = 0
    real = host.git_fingerprint

    def fingerprint() -> str:
        nonlocal calls
        calls += 1
        if calls > 2:  # trust on first run, then before the session; fails after it
            raise PermissionError(13, "denied")
        return real()

    host.git_fingerprint = fingerprint  # type: ignore[method-assign]
    assert run(cfg, host)[-1] == "exit 1"
    assert "push" not in " ".join(host.calls) and host.calls[-1] == "report"


def test_os_error_in_the_preflight_scan_refuses_the_pass(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, git_dir_error=PermissionError(13, "denied"))
    assert run(cfg, host)[-1] == "exit 0"
    assert host.calls == [] and "untrusted" in events(cfg)


@pytest.mark.parametrize(("used", "runs"), [(6, True), (7, False), (9, False)])
def test_work_cap_needs_room_for_a_whole_pass(
    cfg: Config, tmp_path: Path, used: int, runs: bool
) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(used):
        log.write("session_start", stage="implement")
    host = FakeHost(tmp_path)
    out = run(cfg, host)
    assert ("pick" in host.calls) is runs
    if not runs:
        assert "work session cap" in out[0]


def test_idle_picks_do_not_use_the_work_cap(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(30):
        log.write("session_start", stage="pick")
    host = FakeHost(tmp_path)
    run(cfg, host)
    assert "implement" in host.calls
    for _ in range(cfg.daily_pick_cap):
        log.write("session_start", stage="pick")
    assert "daily pick cap" in run(cfg, FakeHost(tmp_path))[0]


def test_resume_check_is_read_only_and_counts_as_a_pick(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, paused=[False, False, False, True]))
    later = FakeHost(tmp_path)
    run(cfg, later)
    check = later.sessions[0]
    assert check.tools == PICK_TOOLS and check.permission_mode == "dontAsk"
    assert RunLog(cfg.state_dir).sessions_today(("check",)) == 1
    log = RunLog(cfg.state_dir)
    for _ in range(cfg.daily_pick_cap - log.sessions_today(("pick", "check"))):
        log.write("session_start", stage="check")
    assert "daily pick cap" in run(cfg, FakeHost(tmp_path))[0]


def test_planted_git_files_stop_the_pass_before_any_claim(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, git_dir_error=HostError("the repository's .git holds a symlink"))
    out = run(cfg, host)
    assert host.calls == [] and "remove it" in out[0] and out[-1] == "exit 0"
    assert events(cfg)[-1] == "untrusted"
    with pytest.raises(HostError):
        Conveyor(cfg, host, RunLog(cfg.state_dir), print).trust()


def test_no_session_runs_unless_the_session_user_is_isolated(cfg: Config, tmp_path: Path) -> None:
    """DRO-87: a session user that can reach the owner's files stops the pass before any
    session, the read-only pick included."""
    host = FakeHost(tmp_path, isolation=["dbx-agent can write /home/kurba"])
    out = run(cfg, host)
    assert "not isolated" in out[0] and "/home/kurba" in out[0] and out[-1] == "exit 0"
    assert host.calls == [] and host.sessions == [] and events(cfg)[-1] == "unsafe"
    dry = FakeHost(tmp_path, isolation=["x"])
    assert "not isolated" in run(cfg, dry, dry_run=True)[0] and dry.sessions == []


def test_sessions_work_in_the_session_users_clone(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    run(cfg, host)
    assert host.prepared == 1
    linear = [s for s in host.sessions if s.agent == "implementer" and s.cwd != tmp_path / BRANCH]
    assert linear and all(s.cwd == cfg.agent_clone for s in linear)
    assert all(not s.cwd.is_relative_to(cfg.repo_dir / "scripts") for s in host.sessions)


def test_failed_fetch_of_main_retries_without_halting(cfg: Config, tmp_path: Path) -> None:
    """Network down or GitHub 5xx is not a planted checkout: no halt, no needs-human; the next
    pass resumes the claim (DRO-76)."""
    host = FakeHost(tmp_path, worktree_error=FetchError("could not fetch main"))
    out = run(cfg, host)
    assert out[-1] == "exit 1" and "report" not in host.calls
    assert events(cfg)[-1] == "fetch_failed"
    assert not (cfg.state_dir / "halted").exists()
    host.calls.clear()
    host.worktree_error = None
    run(cfg, host)
    assert host.calls[:2] == [f"worktree {BRANCH}", "implement"]


def test_unreadable_trusted_file_refuses_the_pass_without_a_traceback(
    cfg: Config, tmp_path: Path
) -> None:
    """chmod 000 on a file the latch hashes (QA round 9 of #44)."""
    host = FakeHost(tmp_path)
    run(cfg, FakeHost(tmp_path))  # records trust
    host.git_fingerprint = lambda: (_ for _ in ()).throw(PermissionError(13, "denied"))  # type: ignore[method-assign]
    assert run(cfg, host)[-1] == "exit 0"
    assert host.calls == [] and events(cfg)[-1] == "untrusted"


def test_caps_reset_at_midnight_in_kyiv(cfg: Config, tmp_path: Path) -> None:
    """22:30 UTC on Dec 14 is 00:30 on Dec 15 in Kyiv: yesterday's sessions no longer count."""
    log = RunLog(cfg.state_dir)
    cfg.state_dir.mkdir(parents=True)
    with log.path.open("a") as f:
        for _ in range(cfg.daily_session_cap):
            f.write(json.dumps({"at": "2026-12-14T21:30:00+00:00", "event": "session_start",
                                "stage": "implement"}) + "\n")  # fmt: skip
    kyiv_next_day = datetime(2026, 12, 14, 22, 30, tzinfo=UTC)
    before = datetime(2026, 12, 14, 21, 45, tzinfo=UTC)
    assert log.sessions_today(("implement",), now=before, tz=cfg.tz) == cfg.daily_session_cap
    assert log.sessions_today(("implement",), now=kyiv_next_day, tz=cfg.tz) == 0
    assert log.sessions_today(("implement",), now=kyiv_next_day) == cfg.daily_session_cap  # UTC


def test_cap_reached_message_names_the_reset(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(cfg.daily_session_cap):
        log.write("session_start", stage="claim")
    host = FakeHost(tmp_path)
    out = run(cfg, host)
    assert "cap reached" in out[0] and "midnight Europe/Kyiv" in out[0] and host.calls == []


def test_clean_removes_only_pushed_branches_once(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    log.write("pushed", issue="DRO-1", branch="dro-1-a")
    log.write("claimed", issue="DRO-2", branch="dro-2-b")
    log.write("needs_human", issue="DRO-3", branch="dro-3-c")
    host = FakeHost(tmp_path)
    conveyor = Conveyor(cfg, host, log, lambda _: None)
    assert conveyor.clean() == 0
    assert conveyor.clean() == 0
    assert host.calls == ["clean dro-1-a", "clean "]
    host.clean_problems = ["uv cache prune: failed"]
    assert conveyor.clean() == 1
