"""CLI used by .github/workflows/controller.yml: `python -m merge_policy.controller`.

For each open pull request it takes the one next step, or says who should. It prints one JSON line
per decision, plus a table for the run page. Without BOT_TOKEN it only prints.

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN (reads), BOT_TOKEN (acts), LINEAR_API_KEY,
AGENTS_PAUSED, GITHUB_STEP_SUMMARY.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from merge_policy.controller.actions import ActionError, act
from merge_policy.controller.sources import (
    Rules,
    not_ours,
    pull_state,
    queue,
    required_checks,
)
from merge_policy.controller.steps import (
    Action,
    PullState,
    Step,
    next_issue,
    next_step,
    out_of_patience,
)
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError, code_owners

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "Dropbox-python"


class Row(NamedTuple):
    subject: str
    step: str
    reason: str
    result: str  # done | not mine | failed


def _pull(gh: GitHub, rules: Rules, pr: dict[str, Any], bot_token: str) -> Row:
    """One pull request; one that cannot be read or moved must not stop the others."""
    number, subject = pr["number"], f"PR #{pr['number']}"
    if why := not_ours(pr, gh.repo):
        return Row(subject, "leave alone", why, "not mine")
    try:
        state = pull_state(gh, rules, number)
    except SourceError as exc:
        return Row(subject, "cannot read", str(exc), "failed")
    step = next_step(state, datetime.now(UTC))
    if not bot_token:
        return Row(subject, step.action, step.reason, "not mine")
    try:
        done = act(step, gh.repo, number, state.sha, bot_token)
    except ActionError as exc:
        _give_up(gh.repo, number, state, str(exc), bot_token)
        return Row(subject, step.action, str(exc), "failed")
    return Row(subject, step.action, step.reason, "done" if done else "not mine")


def _give_up(repo: str, number: int, state: PullState, why: str, bot_token: str) -> None:
    """A step that keeps failing also ends with a human; until then the next run retries it."""
    if out_of_patience(state, datetime.now(UTC)):
        with suppress(ActionError):
            act(Step(Action.CALL_HUMAN, why), repo, number, state.sha, bot_token)


def main() -> int:
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    linear_key = os.environ.get("LINEAR_API_KEY", "")
    # Only an explicit `false` lets it act: an unset or unreadable switch means stop.
    paused = os.environ.get("AGENTS_PAUSED", "").lower() != "false"

    # Linear comes first, because the project label `agents-paused` stops the pull requests too.
    try:
        issues = queue(PROJECT, linear_key, paused)
        paused = issues.paused
        step = next_issue(issues)
        queue_row = Row("queue", step.action, step.reason, "not mine")
    except SourceError as exc:
        paused = True
        queue_row = Row("queue", "cannot read", f"{exc}; so everything waits", "failed")

    rules = Rules(
        policy=Policy.load(ROOT / "policy" / "tiers.yml"),
        required_checks=required_checks(gh),
        code_owners=code_owners(ROOT / ".github" / "CODEOWNERS"),
        linear_key=linear_key,
        paused=paused,
    )
    bot_token = os.environ.get("BOT_TOKEN", "")
    pulls = gh.get_all("pulls?state=open&base=main")
    rows = [*(_pull(gh, rules, pr, bot_token) for pr in pulls), queue_row]

    for row in rows:
        print(json.dumps(row._asdict()))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        lines = ["| | Next step | Why | Controller |", "|--|--|--|--|"]
        for row in rows:
            cells = (" ".join(cell.split()).replace("|", "/") for cell in row)
            lines.append(f"| {' | '.join(cells)} |")
        with Path(summary).open("a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    return int(any(row.result == "failed" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
