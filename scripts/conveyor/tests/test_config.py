"""Settings: parsing, tool allowlists and unsafe permission modes."""

from pathlib import Path

import pytest

from conveyor.config import (
    CLAIM_TOOLS,
    IMPLEMENT_TOOLS,
    PICK_TOOLS,
    REPORT_TOOLS,
    Config,
    ConfigError,
)


def test_defaults_and_overrides() -> None:
    cfg = Config.from_env(
        {
            "CONVEYOR_MAX_TURNS": "50",
            "CONVEYOR_SESSION_HOME": "/srv/agent",
            "CONVEYOR_SESSION_USER": "conveyor-bot",
            "CONVEYOR_ALLOW_WSL_INTEROP": "FALSE",
            "CONVEYOR_IMPLEMENT_TOOLS": "Read, Bash(make:*) ,",
        }
    )
    assert cfg.max_turns == 50
    assert cfg.worktree_dir == Path("/srv/agent/conveyor/worktrees")
    assert cfg.agent_clone == Path("/srv/agent/conveyor/repo")
    assert cfg.session_user == "conveyor-bot" and cfg.allow_wsl_interop is False
    default = Config.from_env({})
    assert default.session_user == "dbx-agent" and default.allow_wsl_interop is True
    assert default.agent_home == Path("/home/dbx-agent")
    assert cfg.implement_tools == ("Read", "Bash(make:*)")
    assert cfg.permission_mode == "dontAsk"


def test_pick_tools_cannot_write() -> None:
    assert all("save_" not in t and "Bash" not in t for t in PICK_TOOLS)
    assert "mcp__linear__save_issue" in CLAIM_TOOLS
    assert all(t.startswith("mcp__") and "*" not in t for t in CLAIM_TOOLS + REPORT_TOOLS)


def test_implementer_has_no_github_and_narrow_linear() -> None:
    assert not any("gh" in t for t in IMPLEMENT_TOOLS)
    assert not any(t.startswith("mcp__") and t.endswith("*") for t in IMPLEMENT_TOOLS)


@pytest.mark.parametrize(
    "env",
    [
        {"CONVEYOR_PERMISSION_MODE": "bypassPermissions"},
        {"CONVEYOR_PERMISSION_MODE": "auto"},
        {"CONVEYOR_DAILY_SESSION_CAP": "0"},
        {"CONVEYOR_TIMEOUT_S": "soon"},
        {"CONVEYOR_TIMEOUT_S": "0"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "Read,Bash"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "*"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "Bash(*)"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "Bash(gh api:*)"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "Bash(gh:*)"},
        {"CONVEYOR_IMPLEMENT_TOOLS": "mcp__linear__*"},
        {"CONVEYOR_SESSION_USER": "root"},
        {"CONVEYOR_SESSION_USER": "../etc"},
        {"CONVEYOR_ALLOW_WSL_INTEROP": "yes"},
        {"CONVEYOR_TIMEZONE": "Mars/Olympus_Mons"},
        {"CONVEYOR_TIMEZONE": "../../etc/passwd"},
    ],
)
def test_bad_settings_are_refused(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        Config.from_env(env)


def test_caps_follow_kyiv_by_default() -> None:
    assert Config.from_env({}).timezone == "Europe/Kyiv"
    assert Config.from_env({"CONVEYOR_TIMEZONE": "UTC"}).tz.key == "UTC"
