"""Settings: parsing, tool allowlists and unsafe permission modes."""

from pathlib import Path

import pytest

from conveyor import config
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


READ = {
    "get_project", "list_issues", "get_issue", "list_comments", "get_document", "list_documents",
    "ListProjects", "ListIssues", "ListDocuments",
    "RetrieveEntities", "SearchEntities", "QueryIssueActivity",
}  # fmt: skip
WRITE = {"save_issue", "UpdateIssue", "save_comment", "PostComment"}


def linear_tools(tools: tuple[str, ...]) -> set[str]:
    """The Linear tool names of a session, checked to be the same for both server prefixes."""
    by_server = {
        server: {
            t.removeprefix(f"mcp__{server}__") for t in tools if t.startswith(f"mcp__{server}__")
        }
        for server in ("linear", "Linear")
    }
    assert by_server["linear"] == by_server["Linear"]
    assert all(
        not t.startswith("mcp__") or t.startswith(("mcp__linear__", "mcp__Linear__")) for t in tools
    )
    return by_server["linear"]


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        (config.PICK_TOOLS, READ),
        (config.CLAIM_TOOLS, READ | WRITE | {"GetCurrentUser"}),
        (
            config.REPORT_TOOLS,
            {"get_issue", "list_comments", "RetrieveEntities", "SearchEntities"}
            | {"QueryIssueActivity"}
            | WRITE,
        ),
        (config.IMPLEMENT_TOOLS, READ | WRITE),
        (config.REVIEW_READ_TOOLS, READ | {"save_comment", "PostComment"}),
        (config.QA_TOOLS, READ | {"save_comment", "PostComment"}),
        (config.READY_CHECK_TOOLS, {"get_issue", "get_project", "RetrieveEntities"}),
    ],
    ids=["pick", "claim", "report", "implement", "review", "qa", "ready-check"],
)
def test_each_session_gets_exactly_its_linear_tools(
    tools: tuple[str, ...], expected: set[str]
) -> None:
    # mcp.linear.app renamed its tools (2026-12-23); the old names stay for claude.ai sessions.
    # An exact set, so a broader tool (BulkUpdateIssue, Delete*, CreateIssue) fails the test.
    assert linear_tools(tools) == expected
