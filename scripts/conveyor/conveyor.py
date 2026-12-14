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
from pathlib import Path

from conveyor.claim import Claim, ClaimError, parse_claim
from conveyor.config import CLAIM_TOOLS, PICK_TOOLS, REPORT_TOOLS, Config
from conveyor.host import FetchError, Host, HostError, Session, SessionResult
from conveyor.review import ReviewStage
from conveyor.state import RunLog
from conveyor.steward import Steward

Out = Callable[[str], None]
WORK_STAGES = ("claim", "implement", "report")
WORK_PER_PASS = len(WORK_STAGES)
TRUST_FILE = "trusted.fingerprint"
# Written when git could not make a worktree. Something in the checkout is broken or
# planted (security round 8, A4), so every later claim would end the same way: halt the
# conveyor, not just the issue, until a human looks and runs `make conveyor-trust`. A failed
# fetch of main does not halt (DRO-76): the claim stays pending and the next pass resumes it.
HALT_FILE = "halted"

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
comment. Do not claim it again. First check that the claim still stands: if {issue} has
needs-human, is not In Progress, or has no claim comment for branch {branch}, change nothing
and stop. Your working directory is a fresh git worktree on branch
{branch}. Follow CLAUDE.md and your agent definition, with one exception: you have no GitHub
access and do not push. Commit your work on {branch}; the last commit must carry the trailer
line `Agent-PR: open`. When you end, the conveyor pushes {branch} and the agent-pr relay opens
the draft PR. In your handoff, name the branch instead of the PR link.
Hooks are off in this session, so nothing formats or checks your edits for you: run
`make format` and then `make check` yourself, and commit only when `make check` passes.
If you cannot finish, add `needs-human` to {issue} with one concrete question and stop."""

CHECK_PROMPT = """You run headless for the conveyor (DRO-74). Check, reading Linear only, whether
the claim on issue {issue} (branch {branch}) still stands before its work is pushed. Change
nothing. Answer PAUSED if the Linear project Dropbox-python has the label agents-paused.
Otherwise answer GONE if {issue} has the label needs-human, is not In Progress, or has no
"**Claim ·" comment naming branch {branch}. Otherwise answer STANDS. Your final line must be
STANDS, GONE or PAUSED."""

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


def _detail(exc: Exception) -> str:
    """Command output behind an error, for the local log only (never Linear)."""
    return exc.detail if isinstance(exc, HostError) else type(exc).__name__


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
        """One pass. Exit code: 0 done or nothing to do, 1 a step failed.

        Order: gates (kill switch, halt, .git, trust), a resumed push or claim, the review
        stage (at most one PR's roles), the Steward (at most one red PR), then the pick under its
        own budgets."""
        if not self._gates(dry_run):
            return 0
        if not dry_run and (self.log.pending_push() or self.log.pending_claim()):
            # Resumed work obeys the work caps and the back-off, like a new claim.
            return self._resume() if self._budget_left(dry_run) else 0
        review = ReviewStage(self.cfg, self.host, self.log, self.out, self._session)
        if (reviewed := review.run(dry_run)) is not None:
            return reviewed
        # Red agent PRs next (DRO-77): own budget, not held back by the idle-pick back-off.
        # A Steward run that did its work (a pushed fix, a round-limit handoff) ends the pass;
        # one that failed hands the PR to a human and the pass goes on: a red PR never blocks
        # new work (DRO-75 C4).
        fixed = Steward(self.cfg, self.host, self.log, self.out).run(dry_run)
        if fixed == 0 or (fixed is not None and self.host.paused_variable()):
            return fixed or 0
        if not self._budget_left(dry_run):
            return fixed or 0
        return max(fixed or 0, self._pick_and_claim(dry_run))

    def _pick_and_claim(self, dry_run: bool) -> int:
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

    def _resume(self) -> int:
        """Finish work a kill switch interrupted: a push first, then a claim."""
        if waiting := self.log.pending_push():
            return self._resume_push(Claim(*waiting))
        pending = self.log.pending_claim()
        assert pending is not None  # noqa: S101 - run() checked
        claim = Claim(*pending)
        self.out(f"resuming {claim.issue}: claimed earlier, never implemented")
        return self._implement(claim)

    def _resume_push(self, claim: Claim) -> int:
        """Push work whose push waited on the kill switch, if its claim still stands: the owner
        may have undone the claim or added needs-human meanwhile. A pause keeps it pending."""
        self.out(f"resuming {claim.issue}: implemented earlier, push waited on the kill switch")
        prompt = CHECK_PROMPT.format(issue=claim.issue, branch=claim.branch)
        result = self._session("check", self._linear_session(prompt, PICK_TOOLS), issue=claim.issue)
        answer = _last_line(result.text)
        if answer == "GONE":
            self.out(f"{claim.issue}: the claim no longer stands; not pushed")
            self.log.write("push_refused", issue=claim.issue, error="claim no longer stands")
            return 0
        if answer not in {"STANDS", "PAUSED"}:
            self.out(f"{claim.issue}: could not check the claim ({result.detail}); retry later")
            return 1
        # PAUSED means wait, not gone. The check can take minutes: re-read the variable too.
        if answer == "PAUSED" or self.host.paused_variable():
            reason = "agents-paused label" if answer == "PAUSED" else "AGENTS_PAUSED"
            self.out(f"paused ({reason}) before the resumed push of {claim.issue}; still pending")
            self.log.write("paused", issue=claim.issue, reason=f"{reason} before resumed push")
            if answer == "PAUSED":  # back off: a label-only pause would otherwise cost a session
                self.log.write("pick_answer", answer="paused", issue=claim.issue)
            return 0
        return self._push(claim, self.cfg.worktree_dir / claim.branch, "resumed after pause")

    def _gates(self, dry_run: bool) -> bool:
        """The kill switch, a halt, a planted .git and the trust latch."""
        if self.host.paused_variable():
            reason = "the repository variable AGENTS_PAUSED is true, missing or unreadable"
            self.out(f"paused: {reason}; nothing done")
            if not dry_run:
                self.log.write("paused", reason=reason)
            return False
        halt = self.cfg.state_dir / HALT_FILE
        if not dry_run and halt.exists():
            reason = halt.read_text().strip()
            self.out(f"halted: {reason}; fix the checkout, then run `make conveyor-trust`")
            self.log.write("halted", reason=reason)
            return False
        if not dry_run:  # before any Linear write: a claim would only end in needs-human
            try:
                self.host.check_git_dir()
            except (HostError, OSError) as exc:
                self.out(f"{exc}; remove it and see where it pointed, then retry; nothing done")
                self.log.write("untrusted", reason=str(exc))
                return False
        if not dry_run:
            try:
                trusted = self._trusted()
            except OSError as exc:  # an unreadable file is a change too (QA round 9)
                self.out(f"cannot read what the trust latch covers ({exc}); nothing done")
                self.log.write("untrusted", reason=f"unreadable: {exc}")
                return False
            if not trusted:
                return False
        return self._isolated(dry_run)

    def _isolated(self, dry_run: bool) -> bool:
        """Sessions run as a dedicated user (DRO-87); never start one unless it is isolated."""
        if problems := self.host.prepare_sessions():
            self.out("the session user is not isolated; nothing done: " + "; ".join(problems))
            if not dry_run:
                self.log.write("unsafe", problems=problems)
            return False
        return True

    def trust(self) -> None:
        """Record the current git config, hooks and conveyor code as trusted (by hand only).
        Refuses (HostError) while .git holds something host git would refuse anyway."""
        self.host.check_git_dir()
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.state_dir / TRUST_FILE).write_text(self.host.git_fingerprint() + "\n")
        (self.cfg.state_dir / HALT_FILE).unlink(missing_ok=True)
        self.log.write("trusted")

    def clean(self) -> int:
        """Remove the worktrees and session branches whose work is on GitHub (`pushed`), then
        prune the sessions' package caches. Keeps every other worktree: a pending push or
        claim, and work parked with needs-human, which a human may still want to read."""
        cleaned = {
            str(b)
            for r in self.log.records()
            if r["event"] == "cleaned"
            for b in r.get("branches", [])
        }
        keep = {b for b in (self.log.pending_push(), self.log.pending_claim()) if b}
        pushed = [
            str(r.get("branch", ""))
            for r in self.log.records()
            if r["event"] == "pushed" and r.get("branch")
        ]
        branches = sorted(set(pushed) - cleaned - {branch for _, branch in keep})
        removed, problems = self.host.clean(branches)
        self.log.write("cleaned", branches=removed, problems=problems)
        for problem in problems:
            self.out(problem)
        self.out(f"removed {len(removed)} finished worktree(s) and pruned the session caches")
        return 1 if problems else 0

    def _trusted(self) -> bool:
        """Refuse to run any git command if what the host trusts changed since it was recorded,
        e.g. a session planted a hook or edited the conveyor (review of #44). First run: record."""
        path = self.cfg.state_dir / TRUST_FILE
        if not path.exists():
            self.trust()
            return True
        trusted, now = path.read_text().strip(), self.host.git_fingerprint()
        if trusted == now:
            return True
        old, new = set(trusted.splitlines()), set(now.splitlines())
        changed = sorted({line.split("  ", 1)[-1] for line in old ^ new})
        self.out(
            "git config, hooks or conveyor code changed since they were trusted: "
            f"{', '.join(changed)}; review the change, then run `make conveyor-trust`; nothing done"
        )
        self.log.write("untrusted", changed=changed)
        return False

    def _budget_left(self, dry_run: bool) -> bool:
        """Daily caps (a day ends at midnight in `cfg.timezone`) and the back-off after an
        idle pick. The dry run, started by hand, obeys the caps but not the back-off, and logs
        nothing."""
        tz, zone = self.cfg.tz, self.cfg.timezone
        work = self.log.sessions_today(WORK_STAGES, tz=tz)
        cap = self.cfg.daily_session_cap
        if work + WORK_PER_PASS > cap:
            self.out(
                f"daily work session cap reached ({work}/{cap}); nothing claimed until "
                f"midnight {zone}"
            )
            return False
        picks = self.log.sessions_today(("pick", "check"), tz=tz)
        pick_cap = self.cfg.daily_pick_cap
        if picks >= pick_cap:
            self.out(
                f"daily pick cap reached ({picks}/{pick_cap}); nothing claimed until "
                f"midnight {zone}"
            )
            return False
        idle = self.log.last_idle_pick()
        if (
            not dry_run
            and idle
            and (datetime.now(UTC) - idle).total_seconds() < self.cfg.idle_backoff_s
        ):
            self.out(f"last pick found nothing at {idle.astimezone(tz):%H:%M} {zone}; backing off")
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
            cwd=self.cfg.agent_clone,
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
        if self.host.paused_variable():  # the pick can take minutes: check again before writing
            self.out(f"paused before claiming {claim.issue}; nothing claimed")
            self.log.write("paused", issue=claim.issue, reason="AGENTS_PAUSED before claim")
            return 0
        prompt = CLAIM_PROMPT.format(issue=claim.issue, branch=claim.branch)
        result = self._session(
            "claim", self._linear_session(prompt, CLAIM_TOOLS), issue=claim.issue
        )
        answer = _last_line(result.text)
        if answer == "SKIPPED":
            self.log.write("pick_answer", answer="skipped", issue=claim.issue)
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
        except FetchError as exc:  # not the checkout's fault: retry, do not halt (DRO-76)
            self.out(f"{claim.issue}: could not fetch main; the next pass retries the claim")
            self.log.write("fetch_failed", issue=claim.issue, detail=_detail(exc))
            return 1
        except (HostError, OSError) as exc:
            self.log.write("worktree_failed", issue=claim.issue, detail=_detail(exc))
            self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
            (self.cfg.state_dir / HALT_FILE).write_text(
                f"host git could not create the worktree for {claim.branch}: {_detail(exc)}\n"
            )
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
        if self.host.paused_variable():  # the next unpaused pass pushes (pending_push)
            self.out(f"paused while {claim.issue} ran; branch {claim.branch} not pushed yet")
            self.log.write("push_pending", issue=claim.issue, branch=claim.branch)
            return 0
        try:
            changed = self.host.git_fingerprint() != fingerprint
        except OSError:  # an unreadable file is a change too: refuse, with a handoff
            changed = True
        if changed:
            self.log.write("push_refused", issue=claim.issue, error="fingerprint changed")
            reason = "git config, hooks or conveyor code changed during the session; not pushed"
            return self._stop(claim, reason)
        return self._push(claim, worktree, result.detail, result.outcome)

    def _push(self, claim: Claim, worktree: Path, detail: str, outcome: str = "success") -> int:
        """Push the claimed branch, wait for the relay's PR, or hand the issue to a human."""
        try:
            self.host.push_branch(worktree, claim.branch)
        except (HostError, OSError) as exc:
            self.log.write("push_refused", issue=claim.issue, error=str(exc), detail=_detail(exc))
            return self._stop(claim, f"the Implementer session ended ({detail}); not pushed: {exc}")
        self.log.write("pushed", issue=claim.issue, branch=claim.branch)
        pr = self.host.pull_request_url(claim.branch)
        self.log.write("outcome", issue=claim.issue, outcome=outcome, pr=pr)
        self.out(f"{claim.issue}: session {outcome} ({detail}); PR: {pr or 'none'}")
        if pr is None:
            return self._stop(claim, f"the Implementer session ended: {detail}")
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
