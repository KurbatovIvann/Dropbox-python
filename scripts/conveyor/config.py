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

# Per-session tool allowlists, applied with permission mode `dontAsk` (anything else is denied).
# The pick (and so the dry run) gets read tools only; claim and report get the two write tools.
# These lists bound the Linear sessions; for the Implementer they are NOT a security boundary:
# make, uv, pnpm and git aliases can run any command (see the runbook, "Known limit").
PICK_TOOLS = LINEAR_READ
CLAIM_TOOLS = LINEAR_READ + LINEAR_WRITE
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
    # No `gh`: sessions hold no GitHub credential; the conveyor pushes (review of #44, B1).
    *LINEAR_READ,
    *LINEAR_WRITE,
)
# Review roles (DRO-75). Their agent files' Bash hook is off with every other hook, so the
# allowlist is the bound: Reviewer and Security read the diff with git and write only their
# Linear handoff; QA writes tests and runs them like the Implementer (the host pushes only test
# paths). None has GitHub access: the conveyor relays their verdicts.
REVIEW_READ_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git status:*)",
    *LINEAR_READ,
    *_linear("save_comment"),
)
# The check before marking a PR ready reads fields only: no comments, which role sessions can
# write (review of #48, round 2, A1).
READY_CHECK_TOOLS = _linear("get_issue", "get_project")
QA_TOOLS = (
    "Read",
    "Grep",
    "Glob",
    "Edit",
    "Write",
    "Bash(make:*)",
    "Bash(git:*)",
    "Bash(uv:*)",
    "Bash(pnpm:*)",
    *LINEAR_READ,
    *_linear("save_comment"),
)

# `auto` would let a classifier approve calls outside --allowedTools (review of #44, A1).
# `acceptEdits` is allowed for the Implementer only; Linear sessions always use `dontAsk`.
SAFE_PERMISSION_MODES = frozenset({"dontAsk", "acceptEdits"})


class ConfigError(ValueError):
    """A setting is malformed or unsafe."""


@dataclass(frozen=True)
class Config:
    repo: str = "KurbatovIvann/Dropbox-python"
    repo_dir: Path = ROOT
    worktree_dir: Path = _DATA / "worktrees"
    state_dir: Path = _DATA / "state"
    # Work sessions (claim, implement, report) and pick sessions have separate daily budgets,
    # so idle polls answering NONE cannot use up the day (review of #44).
    daily_session_cap: int = 9
    daily_pick_cap: int = 40
    idle_backoff_s: int = 3600
    pick_max_turns: int = 30
    max_turns: int = 200
    timeout_s: int = 3 * 3600
    pick_timeout_s: int = 600
    pr_wait_s: int = 300
    # Review stage (DRO-75): own daily budget, so reviews never starve claims or the reverse.
    daily_review_cap: int = 12
    review_max_turns: int = 120
    review_timeout_s: int = 3600
    preview_wait_s: int = 900
    # A relayed verdict normally shows up in about a minute; after this, relay it again.
    relay_wait_s: int = 1200
    review_attempts: int = 2  # role sessions per HEAD that may end without a verdict
    # Accounts whose qa / ai-review / security-review statuses count: the relay's bot.
    verdict_creators: tuple[str, ...] = ("dropbox-python-agent[bot]",)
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
            "daily_pick_cap",
            "idle_backoff_s",
            "pick_max_turns",
            "max_turns",
            "timeout_s",
            "pick_timeout_s",
            "pr_wait_s",
            "daily_review_cap",
            "review_max_turns",
            "review_timeout_s",
            "preview_wait_s",
            "relay_wait_s",
            "review_attempts",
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
        positive = ("daily_session_cap", "daily_pick_cap", "pick_max_turns", "max_turns")
        review = ("daily_review_cap", "review_max_turns", "review_timeout_s", "review_attempts")
        for name in (*positive, *review, "timeout_s", "pick_timeout_s"):
            if getattr(self, name) < 1:
                raise ConfigError(f"{name} must be at least 1")
        for tool in self.implement_tools:
            if tool in {"*", "Bash", "Bash(*)", "Bash(:*)"} or tool.endswith("__*"):
                raise ConfigError(f"implement tool {tool!r} is too broad")
            if "gh" in tool.replace("(", " ").replace(":", " ").split():
                raise ConfigError(f"implement tool {tool!r}: sessions get no GitHub access")
        return self
