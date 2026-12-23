"""The systemd units and their installer (DRO-76), against fake systemctl, gh, sudo and make."""

import re
import stat
import subprocess
from pathlib import Path

from .fakes import main_checkout

SYSTEMD = Path(__file__).resolve().parents[1] / "systemd"
INSTALL = SYSTEMD / "install.sh"

FAKES = {
    "systemctl": 'echo "systemctl $*" >> "$LOG"',
    "loginctl": 'echo "loginctl $*" >> "$LOG"; [ "$1" = show-user ] && echo yes; exit 0',
    "id": '[ "$1" = -u ] && { echo 1000; exit 0; }; exit 0',
    "uv": "exit 0",
    "gh": """echo "gh $*" >> "$LOG"
case "$1" in
  auth) exit 0 ;;
  api) [ -n "$FAKE_PAUSED" ] && echo "$FAKE_PAUSED" && exit 0
       echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;;
esac""",
    # `sudo -n -u dbx-agent -- env -i ... claude mcp list`
    # Claude Code prints the mark as U+2713 or U+2714 depending on the version.
    "sudo": 'echo "sudo $*" >> "$LOG"; [ "$FAKE_LINEAR" = 1 ] && '
    'echo "linear: https://mcp.linear.app/mcp (HTTP) - ${FAKE_MARK:-✓} Connected"; exit 0',
    "make": 'echo "make $*" >> "$LOG"; exit "${FAKE_SMOKE_RC:-0}"',
}


def install(tmp_path: Path, *args: str, **env: str) -> tuple[int, str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in FAKES.items():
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


def units(tmp_path: Path) -> list[str]:
    unit_dir = tmp_path / "config" / "systemd" / "user"
    return sorted(p.name for p in unit_dir.glob("*")) if unit_dir.exists() else []


def test_timer_every_15_minutes_catches_up_once() -> None:
    timer = (SYSTEMD / "dbx-conveyor.timer").read_text()
    assert "OnCalendar=*:0/15" in timer and "Persistent=true" in timer
    service = (SYSTEMD / "dbx-conveyor.service").read_text()
    assert (
        "Type=oneshot" in service
        and "ExecStart=/usr/bin/make --no-print-directory conveyor\n" in service
    )
    assert service.index("ExecStartPre=@PREFLIGHT@ @REPO_DIR@") < service.index("ExecStart=")


def test_installs_and_enables_only_after_the_smoke_test(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false")
    assert code == 0, out
    assert calls.index("conveyor-smoke") < calls.index("enable --now")
    assert units(tmp_path) == [
        "dbx-conveyor-clean.service",
        "dbx-conveyor-clean.timer",
        "dbx-conveyor.service",
        "dbx-conveyor.timer",
    ]
    service = (tmp_path / "config" / "systemd" / "user" / "dbx-conveyor.service").read_text()
    repo = tmp_path / "checkout"
    assert f"WorkingDirectory={repo}\n" in service
    assert not re.search(r"@[A-Z_]+@", service)
    preflight = tmp_path / ".local" / "libexec" / "dbx-conveyor" / "preflight.sh"
    assert f"ExecStartPre={preflight} {repo}\n" in service and preflight.is_file()
    path = next(line for line in service.splitlines() if line.startswith("Environment=PATH="))
    assert str(tmp_path / "bin") in path and "/mnt/" not in path
    assert "gh variable set" not in calls


def test_failed_smoke_test_writes_no_unit(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false", FAKE_SMOKE_RC="1")
    assert code == 1 and "timer NOT enabled" in out
    assert units(tmp_path) == [] and "enable" not in calls


def test_no_linear_login_stops_before_the_smoke_test(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_PAUSED="false")
    assert code == 1 and "make conveyor-setup" in out
    assert "make" not in calls and units(tmp_path) == []


def test_heavy_check_mark_counts_as_connected(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false", FAKE_MARK="✔")
    assert code == 0, out
    assert "make" in calls


def test_missing_kill_switch_variable_is_created_as_false(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_LINEAR="1")
    assert code == 0, out
    assert "gh variable set AGENTS_PAUSED --repo KurbatovIvann/Dropbox-python --body false" in calls


def test_a_set_kill_switch_is_left_alone(tmp_path: Path) -> None:
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="true")
    assert code == 0 and "AGENTS_PAUSED is 'true'" in out and "variable set" not in calls


def test_uninstall_removes_the_units(tmp_path: Path) -> None:
    install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false")
    code, _, calls = install(tmp_path, "--uninstall")
    assert code == 0 and units(tmp_path) == []
    assert "disable --now dbx-conveyor.timer dbx-conveyor-clean.timer" in calls


def test_reinstall_stops_old_timers_before_any_check(tmp_path: Path) -> None:
    """A failed re-install must not leave the earlier timers running (review round 1)."""
    install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false")
    (tmp_path / "calls.log").write_text("")
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false", FAKE_SMOKE_RC="1")
    assert code == 1 and "existing timers stopped" in out
    assert calls.index("disable --now dbx-conveyor.timer") < calls.index("conveyor-smoke")
    assert "stop dbx-conveyor.service dbx-conveyor-clean.service" in calls
    assert "enable" not in calls.replace("disable", "")


def test_missing_kill_switch_is_created_only_after_the_smoke_test(tmp_path: Path) -> None:
    code, _, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_SMOKE_RC="1")
    assert code == 1 and "variable set" not in calls
    code, _, calls = install(tmp_path, FAKE_LINEAR="1")
    assert code == 0 and calls.index("conveyor-smoke") < calls.index("gh variable set")


def git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(["git", *ident, *args], check=True, capture_output=True, cwd=repo)  # noqa: S603, S607


def preflight(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - test-only, fixed argv
        ["/bin/sh", str(SYSTEMD / "preflight.sh"), str(repo)],
        check=False,
        capture_output=True,
        text=True,
    )


def test_preflight_runs_only_a_clean_pulled_main(tmp_path: Path) -> None:
    """The timer runs the checkout as the owner: never an unreviewed branch (review round 1)."""
    repo = main_checkout(tmp_path)
    assert preflight(repo).returncode == 0
    (repo / "README").write_text("changed\n")
    assert "tracked files are changed" in preflight(repo).stderr
    git(repo, "checkout", "-q", "README")
    (repo / "untracked.txt").write_text("ok\n")  # untracked files do not run
    assert preflight(repo).returncode == 0
    git(repo, "checkout", "-q", "-b", "pr-123")
    assert "not main" in preflight(repo).stderr
    git(repo, "checkout", "-q", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "local, unmerged")
    assert "not on origin/main" in preflight(repo).stderr
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    git(repo, "checkout", "-q", "--detach")
    assert "detached" in preflight(repo).stderr


def test_preflight_allows_main_behind_origin(tmp_path: Path) -> None:
    repo = main_checkout(tmp_path)
    git(repo, "commit", "-q", "--allow-empty", "-m", "merged later")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    assert preflight(repo).returncode == 0


def test_install_refuses_a_checkout_off_main(tmp_path: Path) -> None:
    repo = main_checkout(tmp_path)
    git(repo, "checkout", "-q", "-b", "pr-123")
    code, out, calls = install(tmp_path, FAKE_LINEAR="1", FAKE_PAUSED="false")
    assert code == 1 and "not a clean, pulled main" in out
    assert "conveyor-smoke" not in calls and units(tmp_path) == []
