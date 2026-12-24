"""One headless `claude -p` run: what goes in, what comes out."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# Appended to every session's system prompt. Sessions run in dontAsk mode with prefix rules
# such as `Bash(make:*)`, so a compound command (`make check-fast 2>&1 | tail`) is denied as a
# whole; a session that tried one stopped without committing (smoke test, 2026-12-23).
BASH_RULE = (
    "Your Bash tool runs only commands that start with an allowed program (see your allowed "
    "tools); everything else is denied without asking. Run each command on its own: no pipes, "
    "no `;`, `&&` or `||`, no `cd`, no `echo`. The tool already returns the full output and the "
    "exit status, so do not pipe into `tail` or `head`."
)
# Linear's PostComment can target pull requests and their comments, which Linear syncs to
# GitHub; save_comment could not. Nothing but this prompt keeps sessions to the issue (#56).
LINEAR_RULE = (
    "Use the Linear PostComment tool only on the Linear issue you were given, never on a pull "
    "request, a pull request comment or any other entity."
)


@dataclass(frozen=True)
class Session:
    """One headless `claude -p` run of a role. Generic, so later stages (QA, review, Steward,
    release) reuse it with their own agent, prompt and tools."""

    agent: str
    prompt: str
    cwd: Path
    tools: tuple[str, ...]
    max_turns: int
    timeout_s: int
    permission_mode: str = "dontAsk"
    allowed_domains: tuple[str, ...] = ()  # beyond the package registries (QA's preview)


@dataclass(frozen=True)
class SessionResult:
    outcome: str  # success | failure | timeout | max_turns
    detail: str  # fixed wording or the CLI's result subtype, never session output (A3)
    session_id: str = ""
    turns: int = 0
    text: str = ""  # the session's final answer

    @property
    def last_line(self) -> str:
        """The answer the prompts ask for: the last line that is not empty, without backticks."""
        lines = [line.strip().strip("`").strip() for line in self.text.splitlines()]
        return next((line for line in reversed(lines) if line), "")


def parse_session(returncode: int, stdout: str) -> SessionResult:
    """Read `claude -p --output-format json`: one result object (subtype, is_error, ...)."""
    try:
        data = json.loads(stdout.strip().splitlines()[-1]) if stdout.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    subtype = str(data.get("subtype", ""))
    sid, turns = str(data.get("session_id", "")), int(data.get("num_turns") or 0)
    text = str(data.get("result") or "")
    if subtype == "error_max_turns":
        return SessionResult("max_turns", f"hit --max-turns after {turns} turns", sid, turns, text)
    if returncode == 0 and subtype == "success" and not data.get("is_error"):
        return SessionResult("success", "session finished", sid, turns, text)
    kind = subtype if re.fullmatch(r"[a-z_]{1,40}", subtype) else "no result"
    return SessionResult("failure", f"exit {returncode}: {kind}", sid, turns, text)
