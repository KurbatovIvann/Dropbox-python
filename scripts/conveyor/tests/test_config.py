"""Settings: parsing, tool allowlists and unsafe permission modes."""

from pathlib import Path

import pytest

from conveyor.config import PICK_TOOLS, PICK_TOOLS_READ_ONLY, REPORT_TOOLS, Config, ConfigError


def test_defaults_and_overrides() -> None:
    cfg = Config.from_env(
        {
            "CONVEYOR_MAX_TURNS": "50",
            "CONVEYOR_WORKTREE_DIR": "/srv/wt",
            "CONVEYOR_IMPLEMENT_TOOLS": "Read, Bash(make:*) ,",
        }
    )
    assert cfg.max_turns == 50
    assert cfg.worktree_dir == Path("/srv/wt")
    assert cfg.implement_tools == ("Read", "Bash(make:*)")
    assert cfg.permission_mode == "dontAsk"


def test_dry_run_tools_cannot_write() -> None:
    assert all("save_" not in t and "Bash" not in t for t in PICK_TOOLS_READ_ONLY)
    assert "mcp__linear__save_issue" in PICK_TOOLS
    assert all(t.startswith("mcp__") and "*" not in t for t in PICK_TOOLS + REPORT_TOOLS)


@pytest.mark.parametrize(
    "env",
    [
        {"CONVEYOR_PERMISSION_MODE": "bypassPermissions"},
        {"CONVEYOR_DAILY_SESSION_CAP": "0"},
        {"CONVEYOR_TIMEOUT_S": "soon"},
    ],
)
def test_bad_settings_are_refused(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Config.from_env(env)
