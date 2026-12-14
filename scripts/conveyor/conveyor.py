"""One conveyor pass: kill switch, budgets, pick, claim, worktree, Implementer, push, outcome.

The program holds no Linear credential: every Linear read and write happens inside a `claude`
session through its Linear MCP server. The program owns what must be deterministic: the lock,
the budgets, the AGENTS_PAUSED check, worktrees, the push, timeouts and the run log.

Stages: a read-only pick session names the issue; the program validates it; a claim session
claims exactly that issue; the Implementer commits in a fresh worktree; the program pushes.
Because the program knows the issue before any Linear write, every failure after that point
ends in a needs-human report or, after a pause, in a resume on the next pass.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from conveyor.claim import Claim, ClaimError, parse_claim
from conveyor.config import CLAIM_TOOLS, PICK_TOOLS, REPORT_TOOLS, Config
from conveyor.host import Host, HostError, Session, SessionResult
from conveyor.state import RunLog

Out = Callable[[str], None]
WORK_STAGES = ("claim", "implement", "report")
WORK_PER_PASS = len(WORK_STAGES)

PICK_PROMPT = """You run headless, started by the conveyor (DRO-74). This session only READS
Linear: change nothing, write no code, run no commands.
1. If the Linear project Dropbox-python has the label agents-paused, answer NONE.
2. If two issues of the project are already In Progress, answer NONE.
3. Find the next eligible issue (Agent conventions section 3): project Dropbox-python, status
   Todo, label agent-ready, no label needs-human, no assignee, no comment starting with
   "**Claim ·", and every blocked-by issue Done. Take the highest priority first (no priority
   last), then the oldest. If none is eligible, answer NONE.
Your final line must be exactly NONE, or exactly one JSON object and nothing else:
{"issue": "DRO-<n>", "branch": "dro-<n>-<slug>"}
where slug is the issue title in lowercase ASCII words joined by hyphens, branch at most 48
characters, cut at a word boundary."""

CLAIM_PROMPT = """You run headless, started by the conveyor (DRO-74). Claim Linear issue {issue}
for the Implementer, and nothing else: write no code, run no commands, touch no other issue.
First check again: the project Dropbox-python has no label agents-paused, fewer than two of its
issues are In Progress, and {issue} is Todo with agent-ready, without needs-human, assignee or a
"**Claim ·" comment. If any check fails, change nothing and answer SKIPPED.
Otherwise move {issue} to In Progress, assign yourself, and post exactly this comment:
**Claim · Implementer** · branch {branch}
Your final line must be exactly CLAIMED or SKIPPED."""

IMPLEMENT_PROMPT = """You run headless, started by the conveyor (DRO-74). Implement Linear issue
{issue}. The conveyor already claimed it for you: it is In Progress, assigned, and has the claim
comment. Do not claim it again. Your working directory is a fresh git worktree on branch
{branch}. Follow CLAUDE.md and your agent definition, with one exception: you have no GitHub
access and do not push. Commit your work on {branch}; the last commit must carry the trailer
line `Agent-PR: open`. When you end, the conveyor pushes {branch} and the agent-pr relay opens
the draft PR. In your handoff, name the branch instead of the PR link.
If you cannot finish, add `needs-human` to {issue} with one concrete question and stop."""

REPORT_PROMPT = """You run headless for the conveyor (DRO-74). Work on Linear issue {issue}
(branch {branch}) stopped without a pull request: {reason}.
If the Linear project Dropbox-python has the label agents-paused, change nothing; answer PAUSED.
If {issue} already has the label needs-human, or a "**Handoff ·" comment newer than its latest
"**Claim ·" comment, change nothing; answer DONE.
Otherwise add the label needs-human to {issue} and post exactly this one comment, verbatim,
between the lines:
---
{comment}
---
Change nothing else. Your final line must be DONE or PAUSED."""

HANDOFF = """**Handoff · Implementer** · needs-human
- Result: the conveyor stopped: {reason}. No PR was opened.
- Artifacts: run log on the conveyor host (`runs.jsonl`), branch {branch}
- Deviations: none
- Next: human. Question: retry this issue as it is, or does it need a change first?
- Time: see the run log"""


def _last_line(text: str) -> str:
    lines = [line.strip().strip("`").strip() for line in text.splitlines()]
    return next((line for line in reversed(lines) if line), "")


@dataclass
class Conveyor:
    cfg: Config
    host: Host
    log: RunLog
    out: Out

    def run(self, dry_run: bool) -> int:
        """One pass. Exit code: 0 done or nothing to do, 1 a step failed."""
        if not self._may_start(dry_run):
            return 0
        if not dry_run and (pending := self.log.pending_claim()):
            resumed = Claim(*pending)
            self.out(f"resuming {resumed.issue}: claimed earlier, never implemented")
            return self._implement(resumed)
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
        return self._claim(claim)

    def _may_start(self, dry_run: bool) -> bool:
        """The kill switch, then the daily caps (UTC) and the back-off after an idle pick."""
        if self.host.paused_variable():
            reason = "the repository variable AGENTS_PAUSED is true, missing or unreadable"
            self.out(f"paused: {reason}; nothing done")
            if not dry_run:
                self.log.write("paused", reason=reason)
            return False
        return self._budget_left(dry_run)

    def _budget_left(self, dry_run: bool) -> bool:
        """Daily caps (UTC) and the back-off after an idle pick. The dry run, started by hand,
        obeys the caps but not the back-off, and logs nothing."""
        work, cap = self.log.sessions_today(WORK_STAGES), self.cfg.daily_session_cap
        if work + WORK_PER_PASS > cap:
            self.out(f"daily work session cap reached ({work}/{cap}); nothing claimed")
            return False
        picks, pick_cap = self.log.sessions_today(("pick",)), self.cfg.daily_pick_cap
        if picks >= pick_cap:
            self.out(f"daily pick cap reached ({picks}/{pick_cap}); nothing claimed")
            return False
        idle = self.log.last_idle_pick()
        if (
            not dry_run
            and idle
            and (datetime.now(UTC) - idle).total_seconds() < self.cfg.idle_backoff_s
        ):
            self.out(f"last pick found nothing at {idle:%H:%M} UTC; backing off")
            return False
        return True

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

    def _linear_session(self, prompt: str, tools: tuple[str, ...]) -> Session:
        return Session(
            agent="implementer",
            prompt=prompt,
            cwd=self.cfg.repo_dir,
            tools=tools,
            max_turns=self.cfg.pick_max_turns,
            timeout_s=self.cfg.pick_timeout_s,
        )

    def _pick(self, dry_run: bool) -> Claim | None:
        """Read-only: which issue to claim. Always `dontAsk` with read tools only."""
        session = self._linear_session(PICK_PROMPT, PICK_TOOLS)
        if dry_run:  # a dry run writes nothing, not even the local run log
            return parse_claim(self.host.run_session(session).text)
        result = self._session("pick", session)
        try:
            claim = parse_claim(result.text)
        except ClaimError as exc:
            self.log.write("pick_answer", answer="invalid", error=str(exc))
            raise
        if claim is None:
            self.log.write("pick_answer", answer="none")
        else:
            self.log.write("pick_answer", answer="claim", issue=claim.issue, branch=claim.branch)
        return claim

    def _claim(self, claim: Claim) -> int:
        prompt = CLAIM_PROMPT.format(issue=claim.issue, branch=claim.branch)
        result = self._session(
            "claim", self._linear_session(prompt, CLAIM_TOOLS), issue=claim.issue
        )
        answer = _last_line(result.text)
        if answer == "SKIPPED":
            self.out(f"{claim.issue} was no longer eligible; nothing claimed")
            return 0
        if answer != "CLAIMED":  # it may have claimed before it failed: hand it to a human
            return self._stop(claim, f"the claim session ended without an answer ({result.detail})")
        self.log.write("claimed", issue=claim.issue, branch=claim.branch)
        self.out(f"claimed {claim.issue} on branch {claim.branch}")
        return self._implement(claim)

    def _implement(self, claim: Claim) -> int:
        if self.host.paused_variable():  # the next unpaused pass resumes this claim
            self.out(f"paused after claiming {claim.issue}; it resumes on the next pass")
            self.log.write("paused", issue=claim.issue, reason="AGENTS_PAUSED after claim")
            return 0
        try:
            worktree = self.host.create_worktree(claim.branch)
            fingerprint = self.host.git_fingerprint()
        except (HostError, OSError) as exc:
            return self._stop(claim, f"could not create the worktree ({exc})")
        session = Session(
            agent="implementer",
            prompt=IMPLEMENT_PROMPT.format(issue=claim.issue, branch=claim.branch),
            cwd=worktree,
            tools=self.cfg.implement_tools,
            max_turns=self.cfg.max_turns,
            timeout_s=self.cfg.timeout_s,
            permission_mode=self.cfg.permission_mode,
        )
        result = self._session("implement", session, issue=claim.issue, branch=claim.branch)
        if self.host.paused_variable():
            self.out(f"paused while {claim.issue} ran; branch {claim.branch} not pushed")
            self.log.write("paused", issue=claim.issue, reason="AGENTS_PAUSED before push")
            return 0
        try:
            if self.host.git_fingerprint() != fingerprint:
                raise HostError("git config or hooks changed during the session; refusing to push")
            self.host.push_branch(worktree, claim.branch)
        except (HostError, OSError) as exc:
            self.log.write("push_refused", issue=claim.issue, error=str(exc))
            reason = f"the Implementer session ended ({result.detail}); not pushed: {exc}"
            return self._stop(claim, reason)
        self.log.write("pushed", issue=claim.issue, branch=claim.branch)
        pr = self.host.pull_request_url(claim.branch)
        self.log.write("outcome", issue=claim.issue, outcome=result.outcome, pr=pr)
        self.out(f"{claim.issue}: session {result.outcome} ({result.detail}); PR: {pr or 'none'}")
        if pr is None:
            return self._stop(claim, f"the Implementer session ended: {result.detail}")
        return 0

    def _stop(self, claim: Claim, reason: str) -> int:
        """Hand the issue to a human: needs-human plus one handoff comment, via a session."""
        comment = HANDOFF.format(reason=reason, branch=claim.branch)
        prompt = REPORT_PROMPT.format(
            issue=claim.issue, branch=claim.branch, reason=reason, comment=comment
        )
        result = self._session(
            "report", self._linear_session(prompt, REPORT_TOOLS), issue=claim.issue
        )
        answer = _last_line(result.text)
        event = "needs_human" if answer == "DONE" else "needs_human_failed"
        self.log.write(event, issue=claim.issue, reason=reason, answer=answer[:40])
        self.out(f"{claim.issue}: {event.replace('_', ' ')} ({reason})")
        return 1
