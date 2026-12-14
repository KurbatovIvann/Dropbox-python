"""The systemd units and their installer (DRO-76), against fake systemctl, gh, sudo and make."""

import stat
import subprocess
from pathlib import Path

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
    "sudo": 'echo "sudo $*" >> "$LOG"; [ "$FAKE_LINEAR" = 1 ] && '
    'echo "linear: https://mcp.linear.app/mcp (HTTP) - ✓ Connected"; exit 0',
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
    repo = INSTALL.parents[3]
    assert f"WorkingDirectory={repo}\n" in service
    assert "@REPO_DIR@" not in service and "@PATH@" not in service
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
