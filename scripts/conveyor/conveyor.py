"""One conveyor pass: kill switch, caps, pick + claim session, worktree, Implementer, outcome.

The program holds no Linear credential: every Linear read and write happens inside a `claude`
session through its Linear MCP server. The program owns what must be deterministic: the lock,
the session cap, the AGENTS_PAUSED check, worktrees, timeouts and the run log.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from conveyor.claim import Claim, ClaimError, parse_claim
from conveyor.config import PICK_TOOLS, PICK_TOOLS_READ_ONLY, REPORT_TOOLS, Config
from conveyor.host import Host, HostError, Session, SessionResult
from conveyor.state import RunLog

Out = Callable[[str], None]
SESSIONS_PER_PASS = 2  # pick + implement; the needs-human report is exempt (bounded, tiny)

PICK_PROMPT = """You run headless, started by the conveyor (DRO-74). This session only picks
{mode} the next issue. Do not write code, do not run commands, do not touch git.
1. If the Linear project Dropbox-python has the label agents-paused, change nothing and answer NONE.
2. If two issues of the project are already In Progress, change nothing and answer NONE.
3. Find the next eligible issue (Agent conventions section 3): project Dropbox-python, status
   Todo, label agent-ready, no label needs-human, no assignee, no comment starting with
   "**Claim ·", and every blocked-by issue Done. Take the highest priority first (no priority
   last), then the oldest. If none is eligible, answer NONE.
4. {action}
Your final line must be exactly NONE, or exactly one JSON object and nothing else:
{{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}}
where slug is the issue title in lowercase ASCII words joined by hyphens, branch at most 48
characters, cut at a word boundary."""

CLAIM_ACTION = """Claim exactly that one issue: move it to In Progress, assign yourself, and post
the comment `**Claim · Implementer** · branch <branch>`."""
DRY_RUN_ACTION = "This is a dry run: change nothing in Linear. Report the issue you would claim."

IMPLEMENT_PROMPT = """You run headless, started by the conveyor (DRO-74). Implement Linear issue
{issue}. The conveyor already claimed it for you: it is In Progress, assigned, and has the claim
comment. Do not claim it again. Your working directory is a fresh git worktree on branch
{branch}. Follow CLAUDE.md and your agent definition. Open the PR through the agent-pr relay:
the head commit carries the trailer line `Agent-PR: open`, then `git push -u origin {branch}`.
If you cannot finish, add `needs-human` to {issue} with one concrete question and stop."""

REPORT_PROMPT = """You run headless for the conveyor (DRO-74). The Implementer session on Linear
issue {issue} (branch {branch}) ended without a pull request: {reason}.
Unless the Linear project Dropbox-python has the label agents-paused, add the label needs-human
to {issue} and post exactly this one comment, verbatim, between the lines:
---
{comment}
---
Change nothing else. Your final line must be DONE, or PAUSED if you changed nothing."""

HANDOFF = """**Handoff · Implementer** · needs-human
- Result: the conveyor stopped: {reason}. No PR was opened.
- Artifacts: run log on the conveyor host (`runs.jsonl`), branch {branch}
- Deviations: none
- Next: human. Question: retry this issue as it is, or does it need a change first?
- Time: see the run log"""


@dataclass
class Conveyor:
    cfg: Config
    host: Host
    log: RunLog
    out: Out

    def run(self, dry_run: bool) -> int:
        """One pass. Exit code: 0 done or nothing to do, 1 a step failed."""
        if self.host.paused_variable():
            reason = "the repository variable AGENTS_PAUSED is true, missing or unreadable"
            self.out(f"paused: {reason}; nothing done")
            if not dry_run:
                self.log.write("paused", reason=reason)
            return 0
        used, cap = self.log.sessions_today(), self.cfg.daily_session_cap
        if used + SESSIONS_PER_PASS > cap:
            self.out(f"daily session cap reached ({used}/{cap}); nothing claimed")
            return 0
        try:
            claim = self._pick(dry_run)
        except ClaimError as exc:
            self.out(f"pick session gave an invalid answer: {exc}")
            return 1
        if claim is None:
            self.out("nothing to claim")
            return 0
        if dry_run:
            self.out(f"would claim {claim.issue} on branch {claim.branch}")
            return 0
        self.out(f"claimed {claim.issue} on branch {claim.branch}")
        return self._implement(claim)

    def _session(self, stage: str, session: Session, **fields: object) -> SessionResult:
        self.log.write("session_start", stage=stage, agent=session.agent, **fields)
        started = time.monotonic()
        result = self.host.run_session(session)
        self.log.write(
            "session_end",
            stage=stage,
            outcome=result.outcome,
            detail=result.detail,
            session_id=result.session_id,
            turns=result.turns,
            seconds=round(time.monotonic() - started),
            **fields,
        )
        return result

    def _pick(self, dry_run: bool) -> Claim | None:
        prompt = PICK_PROMPT.format(
            mode="(dry run: without claiming)" if dry_run else "and claims",
            action=DRY_RUN_ACTION if dry_run else CLAIM_ACTION,
        )
        session = Session(
            agent="implementer",
            prompt=prompt,
            cwd=self.cfg.repo_dir,
            tools=PICK_TOOLS_READ_ONLY if dry_run else PICK_TOOLS,
            max_turns=self.cfg.pick_max_turns,
            timeout_s=self.cfg.pick_timeout_s,
        )
        if dry_run:  # a dry run writes nothing, not even the local run log
            return parse_claim(self.host.run_session(session).text)
        result = self._session("pick", session)
        try:
            claim = parse_claim(result.text)
        except ClaimError as exc:
            self.log.write("pick_invalid", outcome=result.outcome, error=str(exc))
            raise
        if claim is not None:
            self.log.write("claimed", issue=claim.issue, branch=claim.branch)
        return claim

    def _implement(self, claim: Claim) -> int:
        if self.host.paused_variable():  # switched on during the pick: stop before more work
            self.out(f"paused after claiming {claim.issue}; no session started")
            self.log.write("paused", issue=claim.issue, reason="AGENTS_PAUSED after claim")
            return 0
        try:
            worktree = self.host.create_worktree(claim.branch)
        except (HostError, OSError) as exc:
            return self._stop(claim, f"could not create the worktree ({exc})")
        session = Session(
            agent="implementer",
            prompt=IMPLEMENT_PROMPT.format(issue=claim.issue, branch=claim.branch),
            cwd=worktree,
            tools=self.cfg.implement_tools,
            max_turns=self.cfg.max_turns,
            timeout_s=self.cfg.timeout_s,
        )
        result = self._session("implement", session, issue=claim.issue, branch=claim.branch)
        pr = self.host.pull_request_url(claim.branch)
        self.log.write("outcome", issue=claim.issue, outcome=result.outcome, pr=pr)
        self.out(f"{claim.issue}: session {result.outcome} ({result.detail}); PR: {pr or 'none'}")
        if pr is None:
            return self._stop(claim, f"the Implementer session ended: {result.detail}")
        return 0

    def _stop(self, claim: Claim, reason: str) -> int:
        """Hand the issue to a human: needs-human plus one handoff comment, via a session."""
        comment = HANDOFF.format(reason=reason, branch=claim.branch)
        session = Session(
            agent="implementer",
            prompt=REPORT_PROMPT.format(
                issue=claim.issue, branch=claim.branch, reason=reason, comment=comment
            ),
            cwd=self.cfg.repo_dir,
            tools=REPORT_TOOLS,
            max_turns=self.cfg.pick_max_turns,
            timeout_s=self.cfg.pick_timeout_s,
        )
        result = self._session("report", session, issue=claim.issue)
        answer = (result.text.strip().splitlines() or [""])[-1].strip()
        event = "needs_human" if answer == "DONE" else "needs_human_failed"
        self.log.write(event, issue=claim.issue, reason=reason, answer=answer[:40])
        self.out(f"{claim.issue}: {event.replace('_', ' ')} ({reason})")
        return 1
