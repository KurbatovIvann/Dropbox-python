"""Conveyor settings, read from `CONVEYOR_*` environment variables. The conveyor holds no secret:
Linear is reached only through the Linear MCP server of the session user's `claude` login."""

from __future__ import annotations

import os
import pwd
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parents[2]
_DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "dbx-conveyor"


def _linear(*tools: str) -> tuple[str, ...]:
    """The Linear MCP server is `linear` on WSL and `Linear` in claude.ai sessions. Each name may
    be an old snake_case tool (list_issues, ...) or a capability below; both servers get both
    tool sets, so a server that renamed its tools keeps working (WSL, 2026-12-23)."""
    names = [name for tool in tools for name in _LINEAR_NEW.get(tool, (tool,))]
    return tuple(f"mcp__{server}__{name}" for name in names for server in ("linear", "Linear"))


# The Linear MCP server at mcp.linear.app replaced its snake_case tools (list_issues,
# save_issue, ...) with entity tools (ListIssues, RetrieveEntities, UpdateIssue, ...). A pick
# session allowed only the old names was denied every read and answered NONE (2026-12-23).
_READ_NEW = ("RetrieveEntities", "SearchEntities", "QueryIssueActivity")
_LINEAR_NEW: dict[str, tuple[str, ...]] = {
    "get_project": ("get_project", "ListProjects", *_READ_NEW),
    "list_issues": ("list_issues", "ListIssues", *_READ_NEW),
    "get_issue": ("get_issue", *_READ_NEW),
    "list_comments": ("list_comments", *_READ_NEW),
    "get_document": ("get_document", *_READ_NEW),
    "list_documents": ("list_documents", "ListDocuments", *_READ_NEW),
    # No conveyor prompt creates an issue, so save_issue maps to UpdateIssue only.
    "save_issue": ("save_issue", "UpdateIssue"),
    # PostComment can also target pull requests, which Linear syncs to GitHub: every session's
    # appended system prompt (host.LINEAR_RULE) limits it to the given issue; prompt-only.
    "save_comment": ("save_comment", "PostComment"),
}


def _dedupe(tools: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(tools))


LINEAR_READ = _dedupe(
    _linear(
        "get_project", "list_issues", "get_issue", "list_comments", "get_document", "list_documents"
    )
)
LINEAR_WRITE = _linear("save_issue", "save_comment")

# Per-session tool allowlists, applied with permission mode `dontAsk` (anything else is denied).
# The pick (and so the dry run) gets read tools only; claim and report get the two write tools.
# These lists bound the Linear sessions; for the Implementer they are NOT a security boundary:
# make, uv, pnpm and git aliases can run any command (see the runbook, "Known limit").
PICK_TOOLS = LINEAR_READ
# "Assign yourself": UpdateIssue takes a user id, which only GetCurrentUser gives.
CLAIM_TOOLS = LINEAR_READ + LINEAR_WRITE + _linear("GetCurrentUser")
REPORT_TOOLS = _dedupe(_linear("get_issue", "list_comments") + LINEAR_WRITE)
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
# paths). None has a GitHub credential: the conveyor relays their verdicts. Linear's PostComment
# could still comment on a synced pull request; only the prompt (host.LINEAR_RULE) forbids it.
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
# write (review of #48, round 2, A1). Of the renamed tools only RetrieveEntities fits, and it can
# still select comments when asked, so the prompt forbids that (prompt-only bound, 2026-12-23);
# QueryIssueActivity and SearchEntities return comment text and stay out.
READY_CHECK_TOOLS = tuple(
    f"mcp__{server}__{name}"
    for name in ("get_issue", "get_project", "RetrieveEntities")
    for server in ("linear", "Linear")
)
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
    state_dir: Path = _DATA / "state"
    # Sessions run as this Linux user (DRO-87): its own `claude` login, no gh or SSH credential,
    # no write access to repo_dir, state_dir or the owner's home. Created once by
    # `make conveyor-session-user`. Its clone, worktrees and caches live under its home.
    session_user: str = "dbx-agent"
    session_home: Path | None = None  # default /home/<session_user>
    # Ivan accepted WSL interop as a residual risk (DRO-87 decision, 2026-12-14); `false` makes
    # every pass refuse while interop is on.
    allow_wsl_interop: bool = True
    sudo_bin: str = "/usr/bin/sudo"  # not settable from the environment; tests use a fake
    # Work sessions (claim, implement, report) and pick sessions have separate daily budgets,
    # so idle polls answering NONE cannot use up the day (review of #44). A day is a calendar
    # day in `timezone` (DRO-76: the caps reset at midnight in Kyiv).
    timezone: str = "Europe/Kyiv"
    daily_session_cap: int = 9
    daily_pick_cap: int = 40
    # Steward sessions (fix, report, limit; DRO-77) have their own budget.
    daily_steward_cap: int = 6
    idle_backoff_s: int = 3540  # an hour, less than one late start of the 15-minute timer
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
        strings = ("repo", "claude_bin", "permission_mode", "session_user", "timezone")
        paths = ("repo_dir", "state_dir", "session_home")
        ints = (
            "daily_session_cap",
            "daily_pick_cap",
            "daily_steward_cap",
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
        interop = e.get("CONVEYOR_ALLOW_WSL_INTEROP", "").strip().lower()
        if interop:
            if interop not in {"true", "false"}:
                raise ConfigError("CONVEYOR_ALLOW_WSL_INTEROP must be true or false")
            changes["allow_wsl_interop"] = interop == "true"
        if tools := e.get("CONVEYOR_IMPLEMENT_TOOLS", "").strip():
            changes["implement_tools"] = tuple(t.strip() for t in tools.split(",") if t.strip())
        return replace(cls(), **changes).validated()  # type: ignore[arg-type]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def agent_home(self) -> Path:
        return self.session_home or Path("/home") / self.session_user

    @property
    def agent_clone(self) -> Path:
        """The session user's own clone of the repository; sessions never see repo_dir."""
        return self.agent_home / "conveyor" / "repo"

    @property
    def worktree_dir(self) -> Path:
        return self.agent_home / "conveyor" / "worktrees"

    @property
    def session_dir(self) -> Path:
        """Sessions' package caches and scratch space, owned by the session user."""
        return self.agent_home / "conveyor" / "session"

    def validated(self) -> Config:
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", self.session_user):
            raise ConfigError(f"session user {self.session_user!r} is not a valid user name")
        if self.session_user in {"root", pwd.getpwuid(os.geteuid()).pw_name}:
            raise ConfigError(
                f"sessions must not run as {self.session_user!r}: use a dedicated user (DRO-87)"
            )
        try:
            self.tz  # noqa: B018 - load it once, so a bad name fails before any pass
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"time zone {self.timezone!r} is unknown (install tzdata)") from exc
        if self.permission_mode not in SAFE_PERMISSION_MODES:
            raise ConfigError(f"permission mode {self.permission_mode!r} is not allowed")
        positive = (
            "daily_session_cap",
            "daily_pick_cap",
            "daily_steward_cap",
            "pick_max_turns",
            "max_turns",
        )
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
