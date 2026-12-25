"""CLI used by .github/workflows/controller.yml: `python -m merge_policy.controller`.

For each open pull request it takes the one next step, or says who should, and then it may take the
next issue from Linear. It prints one JSON line per decision, plus a table for the run page. Without
BOT_TOKEN it only prints, and without AGENT_FIRE_TOKEN it takes no issues and starts no agents.

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN (reads), BOT_TOKEN (acts), LINEAR_API_KEY,
AGENTS_PAUSED, AGENT_ROUTINE_ID, AGENT_FIRE_TOKEN, GITHUB_STEP_SUMMARY.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from merge_policy.controller.actions import NEEDS_HUMAN, ActionError, act, open_pull
from merge_policy.controller.sessions import JOBS, start
from merge_policy.controller.sources import (
    Rules,
    is_ours,
    not_ours,
    pull_state,
    queue,
    recent_starts,
    required_checks,
)
from merge_policy.controller.steps import (
    Action,
    PullState,
    Queue,
    Step,
    first_free,
    next_issue,
    next_step,
    out_of_patience,
)
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError, code_owners

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "Dropbox-python"
FINISHED = "finished"
STARTS_PER_DAY = 30  # protects the subscription limit of the owner


class Row(NamedTuple):
    subject: str
    step: str
    reason: str
    result: str  # done | not mine | failed


@dataclass(frozen=True)
class Controller:
    gh: GitHub
    rules: Rules
    bot_token: str
    starts_agents: bool

    def pull(self, pr: dict[str, Any]) -> Row:
        """One pull request; one that cannot be read or moved must not stop the others."""
        subject = f"PR #{pr['number']}"
        if why := not_ours(pr, self.gh.repo):
            return Row(subject, "leave alone", why, "not mine")
        try:
            state = pull_state(self.gh, self.rules, pr["number"])
        except SourceError as exc:
            return self._finished(pr["number"]) or Row(subject, "cannot read", str(exc), "failed")
        step = next_step(state, datetime.now(UTC))
        try:
            note = self._take(step, state, pr)
        except (ActionError, SourceError) as exc:
            if finished := self._finished(pr["number"]):
                return finished
            self._give_up(state, pr["number"], f"{step.action} failed: {exc}")
            return Row(subject, step.action, str(exc), "failed")
        reason = f"{step.reason}, {note}" if note else step.reason
        return Row(subject, step.action, reason, "done" if note == "" else "not mine")

    def _take(self, step: Step, state: PullState, pr: dict[str, Any]) -> str | None:
        """Take the step. Empty text: done; None: somebody else's; other text: why not now."""
        if not self.bot_token:
            return None
        if step.action not in JOBS:
            done = act(step, self.gh.repo, pr["number"], state.sha, self.bot_token)
            return "" if done else None
        if not (state.ours and self.starts_agents):
            return None
        if recent_starts(self.gh, datetime.now(UTC)) >= STARTS_PER_DAY:
            return f"but {STARTS_PER_DAY} sessions started in 24 hours"
        start(step, self.gh.repo, pr["number"], state.sha, self.bot_token)
        return ""

    def _finished(self, number: int) -> Row | None:
        """Auto-merge may end a pull request after this run listed it. That is not a failure."""
        with suppress(SourceError):
            if self.gh.get(f"pulls/{number}").get("state") == "closed":
                reason = "it was merged or closed during this run"
                return Row(f"PR #{number}", FINISHED, reason, "not mine")
        return None

    def _give_up(self, state: PullState, number: int, why: str) -> None:
        """A step that keeps failing also ends with a human; until then the next run retries it."""
        if self.bot_token and out_of_patience(state, datetime.now(UTC)):
            with suppress(ActionError):
                call = Step(Action.CALL_HUMAN, why)
                act(call, self.gh.repo, number, state.sha, self.bot_token)

    def next_task(self, issues: Queue, pulls: list[dict[str, Any]]) -> Row:
        active = [
            pr
            for pr in pulls
            if is_ours(pr) and NEEDS_HUMAN not in {label["name"] for label in pr["labels"]}
        ]
        issues = replace(issues, in_progress=len(active))
        step, issue = next_issue(issues), first_free(issues)
        if not (
            issue and step.action is Action.OPEN_PULL and self.bot_token and self.starts_agents
        ):
            return Row("queue", step.action, step.reason, "not mine")
        try:
            open_pull(issue, self.gh.repo, self.bot_token)
        except ActionError as exc:
            return Row("queue", step.action, f"{step.reason}: {exc}", "failed")
        return Row("queue", step.action, step.reason, "done")


def _report(rows: list[Row]) -> None:
    for row in rows:
        print(json.dumps(row._asdict()))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        lines = ["| | Next step | Why | Controller |", "|--|--|--|--|"]
        for row in rows:
            cells = (" ".join(cell.split()).replace("|", "/") for cell in row)
            lines.append(f"| {' | '.join(cells)} |")
        with Path(summary).open("a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")


def main() -> int:
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    linear_key = os.environ.get("LINEAR_API_KEY", "")
    # Only an explicit `false` lets it act: an unset or unreadable switch means stop.
    paused = os.environ.get("AGENTS_PAUSED", "").lower() != "false"

    # Linear comes first, because the project label `agents-paused` stops the pull requests too.
    trouble = ""
    try:
        issues = queue(gh, PROJECT, linear_key, paused)
    except SourceError as exc:
        issues, trouble = Queue(paused=True), f"{exc}; so everything waits"

    controller = Controller(
        gh,
        Rules(
            policy=Policy.load(ROOT / "policy" / "tiers.yml"),
            required_checks=required_checks(gh),
            code_owners=code_owners(ROOT / ".github" / "CODEOWNERS"),
            linear_key=linear_key,
            paused=issues.paused,
        ),
        bot_token=os.environ.get("BOT_TOKEN", ""),
        starts_agents=bool(os.environ.get("AGENT_FIRE_TOKEN")),
    )
    pulls = gh.get_all("pulls?state=open&base=main")
    rows = [controller.pull(pr) for pr in pulls]
    if trouble:
        rows.append(Row("queue", "cannot read", trouble, "failed"))
    else:
        still_open = [pr for pr, row in zip(pulls, rows, strict=True) if row.step != FINISHED]
        rows.append(controller.next_task(issues, still_open))
    _report(rows)
    return int(any(row.result == "failed" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
