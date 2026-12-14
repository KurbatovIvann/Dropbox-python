"""Read and validate the pick session's final line: `NONE` or {"issue": ..., "branch": ...}."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

ISSUE = re.compile(r"DRO-([1-9][0-9]{0,5})")
BRANCH = re.compile(r"dro-([1-9][0-9]{0,5})(?:-[a-z0-9]+)+")
MAX_BRANCH = 60


class ClaimError(ValueError):
    """The session's answer is neither NONE nor a valid claim."""


@dataclass(frozen=True)
class Claim:
    issue: str  # DRO-42
    branch: str  # dro-42-upload-complete


def parse_claim(text: str) -> Claim | None:
    """None for `NONE`; a Claim for a valid JSON line; ClaimError for anything else.

    The branch becomes a directory name and a git ref, so it is checked strictly."""
    cleaned = (line.strip().strip("`").strip() for line in text.splitlines())
    lines = [line for line in cleaned if line]
    if not lines:
        raise ClaimError("the session gave no answer")
    last = lines[-1]
    if last == "NONE":
        return None
    try:
        data = json.loads(last)
    except ValueError as exc:
        raise ClaimError(f"final line is not NONE or JSON: {last[:120]!r}") from exc
    if not isinstance(data, dict) or set(data) != {"issue", "branch"}:
        raise ClaimError(f"expected keys issue and branch: {last[:120]!r}")
    issue, branch = data["issue"], data["branch"]
    if not isinstance(issue, str) or not (m_issue := ISSUE.fullmatch(issue)):
        raise ClaimError(f"bad issue identifier {issue!r}")
    if not isinstance(branch, str) or not (m_branch := BRANCH.fullmatch(branch)):
        raise ClaimError(f"bad branch name {branch!r}")
    if len(branch) > MAX_BRANCH:
        raise ClaimError(f"branch longer than {MAX_BRANCH} characters")
    if m_issue.group(1) != m_branch.group(1):
        raise ClaimError(f"branch {branch} does not belong to {issue}")
    return Claim(issue, branch)
