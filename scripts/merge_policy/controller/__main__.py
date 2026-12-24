"""CLI used by .github/workflows/controller.yml: `python -m merge_policy.controller`.

Shadow mode: it only prints what it would do, one JSON line per decision, plus a table for the
run page. It has no code that writes to GitHub or Linear, and the workflow's token cannot.

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN, LINEAR_API_KEY, AGENTS_PAUSED, GITHUB_STEP_SUMMARY.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from merge_policy.controller.sources import Rules, not_ours, pull_state, queue, required_checks
from merge_policy.controller.steps import Step, next_issue, next_step
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError, code_owners

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "Dropbox-python"


def _pull(gh: GitHub, rules: Rules, number: int, now: datetime) -> Step:
    return next_step(pull_state(gh, rules, number), now)


def main() -> int:
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    linear_key = os.environ.get("LINEAR_API_KEY", "")
    # Only an explicit `false` runs agents: an unset or unreadable switch means stop.
    paused = os.environ.get("AGENTS_PAUSED", "").lower() != "false"
    rules = Rules(
        policy=Policy.load(ROOT / "policy" / "tiers.yml"),
        required_checks=required_checks(gh),
        code_owners=code_owners(ROOT / ".github" / "CODEOWNERS"),
        linear_key=linear_key,
        paused=paused,
    )
    now = datetime.now(UTC)

    rows: list[tuple[str, str, str]] = []
    failed = False

    def record(subject: str, decide: Callable[[], Step]) -> None:
        """One unreadable subject must not hide the others."""
        nonlocal failed
        try:
            step = decide()
            rows.append((subject, step.action, step.reason))
        except SourceError as exc:
            failed = True
            rows.append((subject, "cannot read", str(exc)))

    for pr in gh.get_all("pulls?state=open&base=main"):
        number = pr["number"]
        if why := not_ours(pr, gh.repo):
            rows.append((f"PR #{number}", "leave alone", why))
        else:
            record(f"PR #{number}", partial(_pull, gh, rules, number, now))
    record("queue", lambda: next_issue(queue(PROJECT, linear_key, paused)))

    for subject, action, reason in rows:
        print(json.dumps({"subject": subject, "would": action, "reason": reason}))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        lines = ["### Shadow mode: nothing was changed", "", "| | Would do | Why |", "|--|--|--|"]
        lines += [f"| {s} | {a} | {r.replace('|', '/')} |" for s, a, r in rows]
        with Path(summary).open("a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
