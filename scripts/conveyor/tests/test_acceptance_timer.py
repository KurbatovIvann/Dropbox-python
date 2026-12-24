"""DRO-76 acceptance tests (QA, ADR-010): written from the issue's "Done when" and the runbook,
against fakes, no network, no real systemd.

- the timer runs one pass every 15 minutes and catches up once (Persistent=true);
- `make conveyor-install` enables nothing until every check and `make conveyor-smoke` passed;
- the kill switch: `AGENTS_PAUSED=true` is never overwritten, and a paused pass starts nothing;
- the daily caps end at midnight Europe/Kyiv, winter and summer time;
- `make conveyor-clean` removes only pushed work and keeps pending claims and pushes.
"""

from __future__ import annotations

import json
import re
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import conveyor.__main__ as cli
import conveyor.state as state_module
from conveyor.config import Config
from conveyor.conveyor import Conveyor
from conveyor.state import RunLog, single_run

from .fakes import FakeHost, main_checkout

SYSTEMD = Path(__file__).resolve().parents[1] / "systemd"
INSTALL = SYSTEMD / "install.sh"
ALL_UNITS = [
    "dbx-conveyor-clean.service",
    "dbx-conveyor-clean.timer",
    "dbx-conveyor.service",
    "dbx-conveyor.timer",
]


# ---------------------------------------------------------------- unit files


def _section(text: str, name: str) -> dict[str, list[str]]:
    """Keys of one [Section] of a unit file; a key may repeat."""
    out: dict[str, list[str]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            current = line.strip("[]")
            continue
        if current == name and "=" in line:
            key, value = line.split("=", 1)
            out.setdefault(key.strip(), []).append(value.strip())
    return out


# Given the units are installed, When 15 minutes pass, Then the timer runs one conveyor pass.
def test_timer_fires_every_15_minutes_and_starts_one_pass() -> None:
    timer = _section((SYSTEMD / "dbx-conveyor.timer").read_text(), "Timer")
    assert timer["OnCalendar"] == ["*:0/15"]
    assert timer.get("Unit", ["dbx-conveyor.service"]) == ["dbx-conveyor.service"]
    install = _section((SYSTEMD / "dbx-conveyor.timer").read_text(), "Install")
    assert install["WantedBy"] == ["timers.target"]
    service = _section((SYSTEMD / "dbx-conveyor.service").read_text(), "Service")
    # A oneshot: systemd never starts a second pass while one runs.
    assert service["Type"] == ["oneshot"]
    # Exactly one real pass: the `conveyor` target, not a dry run or another mode.
    (exec_start,) = service["ExecStart"]
    assert re.fullmatch(r"/usr/bin/make( --no-print-directory)? conveyor", exec_start)
    # Its output goes to the journal (no redirect to a file or to null).
    assert "StandardOutput" not in service or service["StandardOutput"] == ["journal"]


# Given the PC was off, When it boots, Then the timer catches up once, not once per slot.
def test_timer_catches_up_once_after_the_pc_was_off() -> None:
    timer = _section((SYSTEMD / "dbx-conveyor.timer").read_text(), "Timer")
    assert timer["Persistent"] == ["true"]
    # Monotonic triggers would add extra passes at boot on top of the catch-up.
    for extra in ("OnBootSec", "OnStartupSec", "OnActiveSec", "OnUnitActiveSec"):
        assert extra not in timer


def test_cleanup_timer_is_weekly_and_runs_only_the_clean_target() -> None:
    timer = _section((SYSTEMD / "dbx-conveyor-clean.timer").read_text(), "Timer")
    assert len(timer["OnCalendar"]) == 1 and timer["OnCalendar"][0].startswith(("Sun", "weekly"))
    service = _section((SYSTEMD / "dbx-conveyor-clean.service").read_text(), "Service")
    (exec_start,) = service["ExecStart"]
    assert re.fullmatch(r"/usr/bin/make( --no-print-directory)? conveyor-clean", exec_start)


# ---------------------------------------------------------------- the install gate

# Fakes for every external command the installer uses. Each one logs its argv to $LOG.
_FAKES = {
    "systemctl": """echo "systemctl $*" >> "$LOG"
[ "$2" = show-environment ] && exit "${FAKE_SYSTEMD_RC:-0}"
exit 0""",
    "loginctl": 'echo "loginctl $*" >> "$LOG"; [ "$1" = show-user ] && echo no; exit 0',
    "id": """[ "$1" = -u ] && { echo "${FAKE_UID:-1000}"; exit 0; }
[ "$1" = dbx-agent ] && exit "${FAKE_AGENT_RC:-0}"
exit 0""",
    "uv": "exit 0",
    "git": """if [ "$1" = --version ]; then
  echo "git version ${FAKE_GIT_VERSION:-2.43.0}"; exit 0
fi
exec /usr/bin/git "$@" """,
    "gh": """echo "gh $*" >> "$LOG"
case "$1" in
  auth) exit "${FAKE_GH_AUTH_RC:-0}" ;;
  api)
    if [ -n "$FAKE_API_ERROR" ]; then echo "gh: $FAKE_API_ERROR" >&2; exit 1; fi
    if [ -n "$FAKE_PAUSED" ]; then echo "$FAKE_PAUSED"; exit 0; fi
    echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
  variable) exit "${FAKE_SET_RC:-0}" ;;
esac
exit 0""",
    "sudo": """echo "sudo $*" >> "$LOG"
[ "$FAKE_LINEAR" = 1 ] && echo "linear: https://mcp.linear.app/mcp (HTTP) - ✓ Connected"
[ -n "$FAKE_MCP_LINE" ] && echo "$FAKE_MCP_LINE"
exit 0""",
    # Records which unit files exist at the moment the smoke test runs.
    "make": """echo "make $*" >> "$LOG"
echo "units-during-make: $(ls "$XDG_CONFIG_HOME/systemd/user" 2>/dev/null | tr '\\n' ' ')" >> "$LOG"
exit "${FAKE_SMOKE_RC:-0}" """,
}

_GOOD = {"FAKE_LINEAR": "1", "FAKE_PAUSED": "false"}


def _install(tmp_path: Path, *args: str, **env: str) -> tuple[int, str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in _FAKES.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    log.touch()
    repo = tmp_path / "checkout"
    if not repo.exists():
        main_checkout(tmp_path)
    proc = subprocess.run(  # noqa: S603 - test-only, fixed argv
        ["/bin/bash", str(INSTALL), *args],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "USER": "kurba",
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
            "LOG": str(log),
            "CONVEYOR_SESSION_USER": "dbx-agent",
            "CONVEYOR_REPO_DIR": str(repo),
            **env,
        },
    )
    return proc.returncode, proc.stdout + proc.stderr, log.read_text()


def _units(tmp_path: Path) -> list[str]:
    unit_dir = tmp_path / "config" / "systemd" / "user"
    return sorted(p.name for p in unit_dir.iterdir()) if unit_dir.exists() else []


def _enabled_anything(calls: str) -> bool:
    return bool(
        re.search(r"^systemctl --user (enable|start|daemon-reload)", calls, re.MULTILINE)
        or re.search(r"^loginctl enable-linger", calls, re.MULTILINE)
    )


def test_happy_install_writes_no_unit_before_the_smoke_test_passes(tmp_path: Path) -> None:
    code, out, calls = _install(tmp_path, **_GOOD)
    assert code == 0, out
    # While `make conveyor-smoke` ran, no unit file existed yet.
    smoke = re.search(r"^make .*conveyor-smoke\nunits-during-make: (.*)$", calls, re.MULTILINE)
    assert smoke, calls
    assert smoke.group(1).strip() == ""
    assert calls.index("conveyor-smoke") < calls.index("systemctl --user enable --now")
    assert _units(tmp_path) == ALL_UNITS
    assert re.search(r"^systemctl --user enable --now .*dbx-conveyor\.timer", calls, re.MULTILINE)


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({"FAKE_SMOKE_RC": "2"}, "smoke"),
        ({"FAKE_GIT_VERSION": "2.28.0"}, "2.29"),
        ({"FAKE_GIT_VERSION": "2.25.1"}, "2.29"),
        ({"FAKE_GH_AUTH_RC": "1"}, "gh"),
        ({"FAKE_AGENT_RC": "1"}, "dbx-agent"),
        ({"FAKE_LINEAR": "0"}, "Linear"),
        ({"FAKE_UID": "0"}, "root"),
        ({"FAKE_SYSTEMD_RC": "1"}, "systemd"),
        ({"FAKE_PAUSED": "", "FAKE_SET_RC": "1"}, "AGENTS_PAUSED"),
    ],
)
def test_any_failed_check_enables_nothing(tmp_path: Path, env: dict[str, str], why: str) -> None:
    code, out, calls = _install(tmp_path, **{**_GOOD, **env})
    assert code != 0, out
    assert re.search(why, out), out
    assert re.search(r"NOT enabled", out), out
    assert _units(tmp_path) == []
    assert not _enabled_anything(calls), calls


def test_a_failed_check_before_the_smoke_test_does_not_run_it(tmp_path: Path) -> None:
    for env in ({"FAKE_GIT_VERSION": "2.20.0"}, {"FAKE_GH_AUTH_RC": "1"}, {"FAKE_LINEAR": "0"}):
        code, _, calls = _install(tmp_path, **{**_GOOD, **env})
        assert code != 0
        assert not re.search(r"conveyor-smoke", calls), (env, calls)


# ---------------------------------------------------------------- the kill switch


def test_install_leaves_a_true_kill_switch_alone(tmp_path: Path) -> None:
    for value in ("true", "TRUE", "1"):
        code, out, calls = _install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED=value)
        assert code == 0, out
        assert not re.search(r"gh variable set", calls), calls
        assert re.search(r"paused", out)


def test_install_never_overwrites_the_kill_switch_when_it_cannot_read_it(tmp_path: Path) -> None:
    """A GitHub 5xx, a rate limit or a network blip while reading AGENTS_PAUSED is not "the
    variable is missing": the variable may well be `true`. Only a 404 may create it as false."""
    for error in ("Server Error (HTTP 502)", "API rate limit exceeded (HTTP 403)", "timeout"):
        _, out, calls = _install(tmp_path, FAKE_LINEAR="1", FAKE_API_ERROR=error)
        assert not re.search(r"gh variable set AGENTS_PAUSED", calls), (error, out)


def test_install_creates_a_missing_kill_switch_as_false(tmp_path: Path) -> None:
    code, out, calls = _install(tmp_path, FAKE_LINEAR="1")  # gh api answers 404
    assert code == 0, out
    assert re.search(r"^gh variable set AGENTS_PAUSED .*--body false", calls, re.MULTILINE)


@pytest.mark.parametrize("paused", [[True], [False, True], [False, False, True]])
def test_a_timer_pass_while_paused_starts_no_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paused: list[bool]
) -> None:
    """The timer runs `make conveyor`, i.e. the CLI's normal pass: paused at start, before the
    claim or before the worktree, it never reaches the Implementer or a push."""
    cfg = Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)
    host = FakeHost(tmp_path, paused=list(paused))
    monkeypatch.setattr(Config, "from_env", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(cli, "LocalHost", lambda _cfg: host)
    assert cli.main([]) == 0
    assert "implement" not in host.calls
    assert not any(c.startswith("push") for c in host.calls)
    if paused == [True]:
        assert host.sessions == []


# ---------------------------------------------------------------- caps by Kyiv day


class _Clock:
    """Freeze `datetime.now` inside conveyor.state (the run log and the cap count)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
        fixed = now

        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[no-untyped-def]
                return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

        monkeypatch.setattr(state_module, "datetime", Frozen)


def _sessions_at(cfg: Config, at: datetime, stage: str, n: int) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with RunLog(cfg.state_dir).path.open("a", encoding="utf-8") as f:
        for _ in range(n):
            rec = {"at": at.isoformat(timespec="seconds"), "event": "session_start", "stage": stage}
            f.write(json.dumps(rec) + "\n")


def _pass(cfg: Config, tmp_path: Path) -> tuple[FakeHost, list[str]]:
    host = FakeHost(tmp_path)
    lines: list[str] = []
    Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(False)
    return host, lines


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


# (when the cap was used up, the pass time, whether the pass may start). Kyiv is UTC+2 in
# winter and UTC+3 in summer.
def _z(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp).replace(tzinfo=UTC)


_BOUNDARY = [
    # winter: 21:59Z = 23:59 Kyiv on the 14th; 22:00Z = 00:00 Kyiv on the 15th
    (_z("2026-12-14T21:59:00"), _z("2026-12-14T22:00:30"), True),
    (_z("2026-12-14T22:00:00"), _z("2026-12-15T09:00:00"), False),
    (_z("2026-12-14T20:00:00"), _z("2026-12-14T21:59:00"), False),
    # summer: 20:59Z = 23:59 Kyiv on 14 July; 21:00Z = 00:00 Kyiv on 15 July
    (_z("2026-07-14T20:59:00"), _z("2026-07-14T21:00:30"), True),
    (_z("2026-07-14T21:00:00"), _z("2026-07-15T20:59:00"), False),
    (_z("2026-07-14T21:00:00"), _z("2026-07-15T21:00:30"), True),
]


# Given the daily session cap is reached, When the timer fires, Then the conveyor logs
# "cap reached" and starts nothing until the next day (Europe/Kyiv).
@pytest.mark.parametrize("case", _BOUNDARY)
def test_work_cap_ends_at_midnight_kyiv(
    cfg: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[datetime, datetime, bool],
) -> None:
    used_at, now, starts = case
    _sessions_at(cfg, used_at, "implement", cfg.daily_session_cap)
    _Clock(monkeypatch, now)
    host, out = _pass(cfg, tmp_path)
    if starts:
        assert "pick" in host.calls, out
    else:
        assert host.calls == [] and host.sessions == [], out
        assert re.search(r"cap reached", out[0]), out


@pytest.mark.parametrize("case", _BOUNDARY)
def test_pick_cap_ends_at_midnight_kyiv(
    cfg: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[datetime, datetime, bool],
) -> None:
    used_at, now, starts = case
    _sessions_at(cfg, used_at, "pick", cfg.daily_pick_cap)
    _Clock(monkeypatch, now)
    host, out = _pass(cfg, tmp_path)
    if starts:
        assert "pick" in host.calls, out
    else:
        assert host.sessions == [], out
        assert re.search(r"cap reached", out[0]), out


def test_cap_reached_is_printed_to_the_journal_and_nothing_starts(
    cfg: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The timer's service has no output redirect, so stdout is the journal."""
    now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    _sessions_at(cfg, now - timedelta(hours=1), "claim", cfg.daily_session_cap)
    _Clock(monkeypatch, now)
    host = FakeHost(tmp_path)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(cli, "LocalHost", lambda _cfg: host)
    assert cli.main([]) == 0
    assert host.sessions == [] and host.calls == []
    assert re.search(r"cap reached", capsys.readouterr().out)


def test_cap_counts_every_timer_pass_of_the_kyiv_day(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessions from 00:30 Kyiv (the previous UTC day) and 23:30 Kyiv add up to one day."""
    _sessions_at(cfg, datetime(2026, 12, 14, 22, 30, tzinfo=UTC), "implement", 4)
    _sessions_at(cfg, datetime(2026, 12, 15, 21, 30, tzinfo=UTC), "claim", 3)
    _Clock(monkeypatch, datetime(2026, 12, 15, 21, 45, tzinfo=UTC))
    host, out = _pass(cfg, tmp_path)
    assert host.calls == [] and re.search(r"cap reached", out[0]), out  # 7 + 3 > 9


# ---------------------------------------------------------------- clean


def test_clean_keeps_pending_and_parked_work(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    log.write("claimed", issue="DRO-1", branch="dro-1-claimed")  # never implemented
    log.write("claimed", issue="DRO-2", branch="dro-2-waiting")
    log.write("session_start", stage="implement", issue="DRO-2")
    log.write("push_pending", issue="DRO-2", branch="dro-2-waiting")  # push waits on the switch
    log.write("claimed", issue="DRO-3", branch="dro-3-refused")
    log.write("push_refused", issue="DRO-3", branch="dro-3-refused", error="x")
    log.write("needs_human", issue="DRO-3", branch="dro-3-refused")  # parked, never pushed
    log.write("claimed", issue="DRO-4", branch="dro-4-done")
    log.write("pushed", issue="DRO-4", branch="dro-4-done")
    host = FakeHost(tmp_path)
    assert Conveyor(cfg, host, log, lambda _: None).clean() == 0
    assert host.calls == ["clean dro-4-done"]
    assert [r for r in log.records() if r["event"] == "cleaned"][-1]["branches"] == ["dro-4-done"]


def test_clean_waits_for_a_running_pass(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    RunLog(cfg.state_dir).write("pushed", issue="DRO-4", branch="dro-4-done")
    host = FakeHost(tmp_path)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(cli, "LocalHost", lambda _cfg: host)
    with single_run(cfg.state_dir):
        assert cli.main(["--clean"]) == 0
    assert host.calls == []
    assert cli.main(["--clean"]) == 0
    assert host.calls == ["clean dro-4-done"]


# ---------------------------------------------------------------- round 2 (security review fixes)
# Given an earlier install whose timers run, When a re-install fails any check, Then the old
# timers stay stopped. Given a checkout that is not a clean, pulled main, When the timer fires,
# Then the pass is refused before `make` runs. Given AGENTS_PAUSED is missing, When the smoke
# test fails, Then the variable is not created.


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(["git", *ident, *args], check=True, capture_output=True, cwd=repo)  # noqa: S603, S607


def _dirty(repo: Path) -> None:
    (repo / "README").write_text("changed\n")


def _staged(repo: Path) -> None:
    (repo / "README").write_text("staged\n")
    _git(repo, "add", "README")


def _off_main(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "pr-123")


def _detached(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--detach")


def _ahead(repo: Path) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", "local, unmerged")


def _never_fetched(repo: Path) -> None:
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")


_BAD_CHECKOUTS = {
    "dirty": _dirty,
    "staged": _staged,
    "off-main": _off_main,
    "detached": _detached,
    "ahead": _ahead,
    "never-fetched": _never_fetched,
}


def _first(calls: str, pattern: str) -> int:
    match = re.search(pattern, calls, re.MULTILINE)
    assert match, (pattern, calls)
    return match.start()


@pytest.mark.parametrize(
    "failure",
    [
        "dirty",
        "off-main",
        "detached",
        "ahead",
        {"FAKE_GH_AUTH_RC": "1"},
        {"FAKE_LINEAR": "0"},
        {"FAKE_API_ERROR": "Server Error (HTTP 502)"},
        {"FAKE_SMOKE_RC": "2"},
    ],
    ids=lambda f: f if isinstance(f, str) else next(iter(f)),
)
def test_a_failed_reinstall_leaves_the_old_timers_stopped(
    tmp_path: Path, failure: str | dict[str, str]
) -> None:
    code, out, _ = _install(tmp_path, **_GOOD)
    assert code == 0, out
    (tmp_path / "calls.log").write_text("")
    env = dict(_GOOD)
    if isinstance(failure, str):
        _BAD_CHECKOUTS[failure](tmp_path / "checkout")
    else:
        env.update(failure)
    code, out, calls = _install(tmp_path, **env)
    assert code != 0, out
    assert "existing timers stopped until all checks pass" in out
    assert "NOT enabled" in out
    stop_timers = _first(
        calls, r"^systemctl --user disable --now dbx-conveyor\.timer dbx-conveyor-clean\.timer$"
    )
    stop_services = _first(
        calls, r"^systemctl --user stop dbx-conveyor\.service dbx-conveyor-clean\.service$"
    )
    # Both happen before any check that talks to gh, the session user or make.
    first_check = re.search(r"^(gh |sudo |make )", calls, re.MULTILINE)
    if first_check:
        assert stop_timers < first_check.start() and stop_services < first_check.start()
    assert not _enabled_anything(calls), calls


def _installed_service(tmp_path: Path, name: str) -> dict[str, list[str]]:
    text = (tmp_path / "config" / "systemd" / "user" / name).read_text()
    return _section(text, "Service")


@pytest.mark.parametrize("unit", ["dbx-conveyor.service", "dbx-conveyor-clean.service"])
def test_every_pass_is_gated_by_the_installed_preflight(tmp_path: Path, unit: str) -> None:
    code, out, _ = _install(tmp_path, **_GOOD)
    assert code == 0, out
    service = _installed_service(tmp_path, unit)
    repo = tmp_path / "checkout"
    preflight = tmp_path / ".local" / "libexec" / "dbx-conveyor" / "preflight.sh"
    # Exactly one ExecStartPre, without the `-` prefix: systemd then runs no ExecStart when
    # it exits non-zero. It is the copy outside the checkout, so a branch cannot change it.
    assert service["ExecStartPre"] == [f"{preflight} {repo}"]
    assert not str(preflight).startswith(str(repo) + "/")
    assert preflight.read_bytes() == (SYSTEMD / "preflight.sh").read_bytes()
    assert len(service["ExecStart"]) == 1 and "make" in service["ExecStart"][0]


@pytest.mark.parametrize("bad", sorted(_BAD_CHECKOUTS))
def test_the_installed_preflight_refuses_each_unsafe_checkout(tmp_path: Path, bad: str) -> None:
    code, out, _ = _install(tmp_path, **_GOOD)
    assert code == 0, out
    repo = tmp_path / "checkout"
    pre = _installed_service(tmp_path, "dbx-conveyor.service")["ExecStartPre"][0].split()

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(pre, check=False, capture_output=True, text=True)  # noqa: S603

    assert run().returncode == 0
    _BAD_CHECKOUTS[bad](repo)
    refused = run()
    assert refused.returncode != 0, bad
    assert "dbx-conveyor: not starting" in refused.stderr


@pytest.mark.parametrize("bad", sorted(_BAD_CHECKOUTS))
def test_install_refuses_each_unsafe_checkout_before_the_smoke_test(
    tmp_path: Path, bad: str
) -> None:
    _BAD_CHECKOUTS[bad](main_checkout(tmp_path))
    code, out, calls = _install(tmp_path, **_GOOD)
    assert code != 0 and "NOT enabled" in out, out
    assert "conveyor-smoke" not in calls
    assert _units(tmp_path) == [] and not _enabled_anything(calls)


@pytest.mark.parametrize(
    "env",
    [
        {"FAKE_SMOKE_RC": "2"},
        {"FAKE_LINEAR": "0"},
        {"FAKE_GH_AUTH_RC": "1"},
    ],
    ids=lambda e: next(iter(e)),
)
def test_a_missing_kill_switch_is_not_created_when_install_fails(
    tmp_path: Path, env: dict[str, str]
) -> None:
    code, out, calls = _install(tmp_path, **{"FAKE_LINEAR": "1", **env})  # gh api: 404
    assert code != 0, out
    assert "gh variable set" not in calls
    assert "created the repository variable" not in out


def test_a_kill_switch_read_error_stops_install_before_the_smoke_test(tmp_path: Path) -> None:
    code, out, calls = _install(tmp_path, FAKE_LINEAR="1", FAKE_API_ERROR="Server Error (HTTP 502)")
    assert code != 0 and "NOT enabled" in out, out
    assert "conveyor-smoke" not in calls and "gh variable set" not in calls
    assert _units(tmp_path) == []


@pytest.mark.parametrize(
    "line",
    [
        "linear: https://mcp.linear.app/mcp (HTTP) - ✗ Failed to connect",
        "linear: https://mcp.linear.app/mcp (HTTP) - ⚠ Needs authentication (not connected)",
        "not-linear: https://example.test/mcp (HTTP) - ✓ Connected",
    ],
)
def test_only_a_connected_linear_mcp_passes(tmp_path: Path, line: str) -> None:
    code, out, calls = _install(tmp_path, FAKE_LINEAR="0", FAKE_PAUSED="false", FAKE_MCP_LINE=line)
    assert code != 0 and "Linear" in out, out
    assert "conveyor-smoke" not in calls and _units(tmp_path) == []


def test_uninstall_stops_a_running_pass_and_removes_the_preflight(tmp_path: Path) -> None:
    code, out, _ = _install(tmp_path, **_GOOD)
    assert code == 0, out
    (tmp_path / "calls.log").write_text("")
    code, out, calls = _install(tmp_path, "--uninstall")
    assert code == 0, out
    assert re.search(
        r"^systemctl --user stop dbx-conveyor\.service dbx-conveyor-clean\.service$",
        calls,
        re.MULTILINE,
    )
    assert _units(tmp_path) == []
    assert not (tmp_path / ".local" / "libexec" / "dbx-conveyor" / "preflight.sh").exists()
    assert (tmp_path / "checkout").is_dir()  # the checkout itself is untouched
