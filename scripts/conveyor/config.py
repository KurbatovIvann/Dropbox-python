"""Conveyor settings, read from `CONVEYOR_*` environment variables. The conveyor holds no secret:
Linear is reached only through the Linear MCP server of the signed-in `claude` CLI."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "dbx-conveyor"


def _linear(*tools: str) -> tuple[str, ...]:
    """The Linear MCP server is `linear` on WSL and `Linear` in claude.ai sessions."""
    return tuple(f"mcp__{server}__{tool}" for tool in tools for server in ("linear", "Linear"))


LINEAR_READ = _linear(
    "get_project", "list_issues", "get_issue", "list_comments", "get_document", "list_documents"
)
LINEAR_WRITE = _linear("save_issue", "save_comment")

# Per-session tool allowlists. With permission mode `dontAsk` anything else is denied, so the
# dry run is read-only by construction. Never `bypassPermissions`.
PICK_TOOLS_READ_ONLY = LINEAR_READ
PICK_TOOLS = LINEAR_READ + LINEAR_WRITE
REPORT_TOOLS = _linear("get_issue", "list_comments") + LINEAR_WRITE
IMPLEMENT_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Edit",
    "Write",
    "Bash(make:*)",
    "Bash(git:*)",
    "Bash(uv:*)",
    "Bash(pnpm:*)",
    "Bash(gh api:*)",
    "mcp__linear__*",
    "mcp__Linear__*",
)
SAFE_PERMISSION_MODES = frozenset({"dontAsk", "acceptEdits", "auto"})


class ConfigError(ValueError):
    """A setting is malformed or unsafe."""


@dataclass(frozen=True)
class Config:
    repo: str = "KurbatovIvann/Dropbox-python"
    repo_dir: Path = ROOT
    worktree_dir: Path = _DATA / "worktrees"
    state_dir: Path = _DATA / "state"
    daily_session_cap: int = 6
    pick_max_turns: int = 30
    max_turns: int = 200
    timeout_s: int = 3 * 3600
    pick_timeout_s: int = 600
    pr_wait_s: int = 180
    claude_bin: str = "claude"
    permission_mode: str = "dontAsk"
    implement_tools: tuple[str, ...] = IMPLEMENT_TOOLS

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        e = os.environ if env is None else env
        strings = ("repo", "claude_bin", "permission_mode")
        paths = ("repo_dir", "worktree_dir", "state_dir")
        ints = (
            "daily_session_cap",
            "pick_max_turns",
            "max_turns",
            "timeout_s",
            "pick_timeout_s",
            "pr_wait_s",
        )
        changes: dict[str, object] = {}
        for name in (*strings, *paths, *ints):
            raw = e.get(f"CONVEYOR_{name.upper()}", "").strip()
            if not raw:
                continue
            try:
                changes[name] = Path(raw) if name in paths else int(raw) if name in ints else raw
            except ValueError as exc:
                raise ConfigError(f"CONVEYOR_{name.upper()} must be an integer") from exc
        if tools := e.get("CONVEYOR_IMPLEMENT_TOOLS", "").strip():
            changes["implement_tools"] = tuple(t.strip() for t in tools.split(",") if t.strip())
        return replace(cls(), **changes).validated()  # type: ignore[arg-type]

    def validated(self) -> Config:
        if self.permission_mode not in SAFE_PERMISSION_MODES:
            raise ConfigError(f"permission mode {self.permission_mode!r} is not allowed")
        for name in ("daily_session_cap", "pick_max_turns", "max_turns", "timeout_s"):
            if getattr(self, name) < 1:
                raise ConfigError(f"{name} must be at least 1")
        return self
