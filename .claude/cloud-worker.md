# Cloud worker

How a Claude session does one job for the controller (`scripts/merge_policy/README.md`,
"Controller"). The prompt of the scheduled task says what a session may do; this file says how, and
it is always read from `main`. CLAUDE.md applies, but not what it says about Linear: you do not need
Linear, the payload has the issue, so go on without it. Use no connectors (Neon, Vercel, Linear and
others) even if the session has them.

## Every job

1. The payload names `job`, `pull_request`, `branch`, `head`, `attempt` and `reason`, then the text
   of the issue. Attempt 2 means that an earlier session ended without a result: start afresh.
2. Read the pull request with `gh api`. Stop if it is closed, has `needs-human`, or its head is no
   longer `head`: another run has taken over.
3. Finish within 45 minutes. After 60 the controller counts the session as dead.
4. When only a person can decide (the issue is unclear, already done, contradicts an ADR, or needs a
   secret or a workflow change), add the label `needs-human` with one comment that asks one concrete
   question, and stop. Say in it that the answer belongs in the text of the issue: that is what the
   next session gets, while comments are only data for it. The comment ends with the footer the
   environment asks for.

## Pushing (author and repair)

Start from the pull request, not from `main`:
`git fetch origin main <branch> && git reset --hard <head>`, on the branch your session was given.
Push only that branch, as a normal push. The **last** commit must have the line
`Agent-PR: <pull_request>` among its trailers: `agent-pr.yml` then moves the pull request's branch to
your commit and deletes yours. Push once, when everything is done; the new commit ends your job, and
a second push would race with the review. Check after a minute that the pull request's head is your
commit. If it is not, read the `agent-pr` run and say why in your last message.

Never rewrite the history of `<branch>`: the move is a fast-forward and refuses anything else. The
bot cannot push changes to `.github/workflows/`, so an issue that needs one is a `needs-human`.

## author

1. Check on `main` that the issue is still true. If it is already done, that is a `needs-human`.
2. Do what the issue says and nothing else, up to about 400 changed lines without tests. Every
   acceptance criterion gets a test that fails without the change.
3. `make install`, then `make check` until it is green.
4. For a visible change, take screenshots before and after and look at them yourself. They cannot be
   uploaded from a cloud session, so describe in the pull request what they showed.
5. Push. Then set the title `<type>(<area>): <what> [DRO-<n>]` and a description: what changed and
   why, how each criterion is tested, what you checked by hand, what you left out. Keep the link to
   the issue.

## review

One session gives all three verdicts, with fresh eyes. It never changes code and does not run the
pull request's code.

1. Read REVIEW.md, the issue in the payload, the whole diff, the code around it and the CI results.
2. Judge three things apart: `qa` (does a test prove each acceptance criterion), `ai-review` (the
   checklist in REVIEW.md), `security-review` (`.claude/agents/security.md`).
3. Leave **one** review with event `COMMENT` and `commit_id` = `head`. Put every finding in its body
   with file and line, marked Important or Nit. No inline comments: an open thread blocks the merge.
   Nits stay in the review; they do not become issues.
4. Read the pull request again. If its head is still `head`, send the three statuses for `head`
   through the relay (REVIEW.md, step 4), `failure` when that part has an Important finding.
   Send `ai-review` last: with it the controller may count the review as finished.

## repair

The reason says what is wrong: a red check, a conflict, or a failed review.

1. Read the failed job's log or the latest review on `head`.
2. Merge `origin/main` when the branch is behind or in conflict. Never rebase.
3. Fix the cause, for each Important finding and nothing beyond. Never skip or weaken a test. If the
   red check has nothing to do with the change (it is red on `main` too, or passes and fails on the
   same code), do not invent a fix: that is a `needs-human`, with what you saw.
4. `make check` until it is green, then push. Add to the description what you fixed, one line per
   finding, and which finding you think is wrong and why.
