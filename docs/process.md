# How the work is done

Agents write the code, test it, review it and put it into production. The process around them
exists to answer one question: when is it safe to let them do that without a person looking?

This page shows the path of a task, who decides what, what stops a bad change, the numbers, and
what went wrong. The numbers were counted on 23 December 2026 at 19:04 UTC.

## The path of a task

```mermaid
flowchart TD
    spec["Specification in Linear, split into small issues"] -- approved --> code["An agent takes one issue, writes code and unit tests"]
    code --> pr["Draft pull request"]
    pr --> ci["CI: lint, types, tests, security"]
    pr --> review["Other agents: acceptance tests, code review, security review"]
    ci --> gate["merge-policy: is this enough for the risk?"]
    review --> gate
    gate -- "something is red" --> fix["Fix round"] --> pr
    gate -- "low, medium or high risk: automatic" --> main["Merged to main"]
    gate -- "critical: code owner's authority" --> main
    main --> staged["Deployed without visitors and tested"]
    staged -- passes --> live["Visitors get it, tests run again, 10 minutes of watching"]
    staged -- fails --> old["Old version keeps running"]
    live -- passes --> tag["Version tag and release"]
    live -- fails --> back["Back to the last good version"]
```

Linear holds the specifications, the issues, the decisions and a short handoff comment from each
agent. It is a private workspace, so ask Ivan for a look. The code, the rules for agents and all
runs are in this repository.

## Who decides what

| Decision | Who |
| -- | -- |
| Goal, scope, budget, technology, how much autonomy agents get | Ivan. Eleven decision records (ADRs) in Linear hold the main choices |
| Approving a specification | Ivan by design. From 23 December the coordinating agent did it, because Ivan had answered seven questions about scope and authority up front and handed this over |
| How risky a change is | A [script](../scripts/merge_policy/README.md), from the [paths it touches](../policy/tiers.yml). Labels can only raise the result |
| Whether the code is good enough | Agents that did not write it |
| Merging a low, medium or high risk change | Automatic, once the required checks and reviews are green |
| Merging a critical change (deploys, agent rules, CI, the merge policy itself) | Ivan by design. From the evening of 13 December agents also did it on his behalf, with his permission |
| Deploying and rolling back | The [deploy workflow](../.github/workflows/deploy.yml). Agents do not deploy by hand |
| Secrets, sign-ins and paid services | Ivan only |

So both human gates exist in the process, but for much of this project Ivan delegated them. GitHub
shows agents that work through his account as `KurbatovIvann`, so the history alone cannot tell
which of those merges he pressed himself.

## Two ways the agents ran

**Cloud threads built most of it.** A coordinating agent splits the work and starts a separate
thread for each piece. Another thread reviews. On 23 December one standing reviewer thread did the
acceptance tests, code review and security review of the feature pull requests in one pass. Three
green statuses on those pull requests therefore mean one independent reader, not three.

**The local pipeline ("conveyor") is the autonomous version.** It is a
[Python program](../scripts/conveyor) that wakes every 15 minutes on Ivan's computer, takes one
approved issue from Linear and runs a fresh agent session for each step. The sessions work as a
separate Linux user without access to GitHub; the program checks their commits and pushes them.

It has worked on two real tasks. **Neither went from start to merge without help.**

The first was [PR #73](https://github.com/KurbatovIvann/Dropbox-python/pull/73), downloading a file
(DRO-80, 23 December).

| Time (UTC) | Step |
| -- | -- |
| 16:31 | Took the issue |
| 16:41 | Code and unit tests ready |
| 16:58 | Pull request open. Most of the gap was waiting for Ivan to give git a login |
| 17:11 | Acceptance tests, code review and security review green, from three separate sessions |
| 17:16 | Marked ready to merge |
| 17:23 | Merged, after the reviewer thread updated the branch from `main` and checked it again |

According to its run log and the thread that watched it, Ivan was needed five times, mostly during
set-up: for administrator rights and sign-ins, a restart, approving changes to the pipeline's own
code, the git login, and sending the output of a failed set-up. The last update and the merge were
done outside the conveyor.

The second was DRO-31, keeping the database password out of possible logs. The conveyor took the issue
at 18:16 on 23 December, opened [PR #86](https://github.com/KurbatovIvann/Dropbox-python/pull/86) nine
minutes later and had three green reviews 16 minutes after that, with no action by Ivan. Then it got
stuck on a red lint check, in three steps:

1. It stopped itself, because it runs only code that Ivan has confirmed and an unrelated new package
   in `scripts/` had changed what that check covers. Ivan ran the command the next morning, the sixth
   time he was needed.
2. Its repair step prepared the right one-line fix, but the line is in an existing test file. The
   conveyor refuses such edits, so that no agent can weaken a test to get green.
3. It asked for a person by putting the label `needs-human` on the pull request. The session that
   should have written the report and put the same label on the Linear issue crashed.

No person answered that call. The coordinating agent asked the reviewer thread to go on, and it did so
without removing the label, relying on Ivan's general permission to merge. It added the one line to
the conveyor's unchanged commits and merged them as
[PR #89](https://github.com/KurbatovIvann/Dropbox-python/pull/89), so for that line the author and the
reviewer were the same. The change went live on 24 December at 08:43 UTC as v0.15.3. The refusal and
the crash are on the list of things to fix (DRO-116).

## An example: from feedback to production in 75 minutes

On 24 December at 10:57 UTC Ivan wrote down what bothered him in the app: waiting was not shown, it
was unclear where an upload would go, and nobody could tell whether search covers all folders. The
coordinating agent turned that into issues, two threads worked on them in parallel, and the
standing reviewer thread checked each pull request.

| Pull request | What changed | Opened | Merged | Released |
| -- | -- | -- | -- | -- |
| [#91](https://github.com/KurbatovIvann/Dropbox-python/pull/91) | The API runs next to the database | 11:02 | 11:06 | 11:20 |
| [#92](https://github.com/KurbatovIvann/Dropbox-python/pull/92) | Upload sits in the folder and names it | 11:05 | 11:15 | 11:33 |
| [#93](https://github.com/KurbatovIvann/Dropbox-python/pull/93) | Search finds folders too and shows paths | 11:17 | 11:31 | 11:46 |
| [#94](https://github.com/KurbatovIvann/Dropbox-python/pull/94) | Loading states for pages | 11:18 | 11:40 | 11:59 |
| [#95](https://github.com/KurbatovIvann/Dropbox-python/pull/95) | Loading states for buttons and dialogs | 11:42 | 11:54 | 12:12 |

"Released" is when the version tag was made, after ten minutes of watching the new version. The
reviewer asked for changes in #94 and #95. #91 is a critical change, which an agent approved on
Ivan's behalf. #93 and #95 are above our guideline of 400 changed lines without tests.

## What stops a bad change

- **Fast feedback.** Hooks format and lint each file an agent edits, and an agent cannot finish
  while the quick checks are red; after three tries it has to hand over. They also refuse edits to `.env` files, generated code and
  migrations that already ran. In the conveyor the hooks are off for security, and the agent runs
  the same checks itself.
- **The author does not review.** Reviewers start without the author's context and follow
  [REVIEW.md](../REVIEW.md). Acceptance tests are written from the specification by somebody other
  than the author. PR #89 broke this rule for one line, as described above.
- **Risk decides how much checking is needed.** Low risk needs a code review. Medium adds
  acceptance tests, high adds a security review, critical adds the owner's authority. If the script
  cannot read a fact, it refuses.
- **Agents cannot quietly loosen the rules.** The rules, the risk map and the workflows are
  themselves critical.
- **Production changes in one way only.** Before each deploy the workflow checks that critical
  changes were approved. It tests the new version before visitors get it, again afterwards with a
  real sign-in and upload, and returns to the last good version if that fails.
- **Database migrations only add things**, so the previous version of the code keeps working.
- **Backups run daily**, and a restore was rehearsed on 14 December with matching row counts. The
  sign-in accounts are not in the backup.
- **An off switch.** One label in Linear or one variable in GitHub stops the pipeline.

## The numbers

### Pull requests

| Merged on | Pull requests | Median time from opening to merge | With review statuses | Reviewer asked for changes |
| -- | -- | -- | -- | -- |
| 13 December | 27 | 25 min | 9 | 9 |
| 14 December | 16 | 21 min | 15 | 10 |
| 23 December | 31 | 13 min | 31 | 9 |
| **All** | **74** | **16 min** | **55** | **28** |

- 87 were opened: 74 merged, 5 are open and 8 were closed without a merge, four of them trials.
- The 19 without review statuses are 18 from the first day, before the statuses worked, and one that
  only added tests. Some of them were reviewed in comments.
- Reviewers gave 43 red verdicts on 28 commits: 22 from code review, 14 from security, 7 from
  acceptance testing. PR #44, the core of the conveyor, took 8 of those 28 commits.
- 32 of the 74 changed more than 400 lines without tests, which is above our own guideline.
- Reviewers asked for changes in 10 of 16 on 14 December and 9 of 31 on 23 December. That does not
  prove that the code got better: 14 December was mostly the conveyor and deploys, 23 December
  mostly features, and the review had become lighter, as described above.

### Deploys and operations

| What | Count |
| -- | -- |
| Deploy runs since 13 December | 50 |
| Passed | 30, with a median of 17 minutes |
| Cancelled because a newer merge replaced them in the queue | 12 |
| Failed | 7. Six stopped before visitors got the new version. In the seventh the deploy itself passed and only the step that adds the version tag failed |
| Still running at the time of the count | 1 |
| Releases since version tags were added on 14 December | 21, from v0.1.0 to v0.15.0 |
| Scheduled daily backups | 9, all passed |

The automatic return to an older version has not been needed in production. Switching back was
tried by hand in a trial on 13 December.

### Issues

127 issues in Linear: 69 done, 49 in the backlog, 6 planned or in progress, 3 closed as duplicate or
no longer needed. Most of the backlog is small findings from reviews, which are filed instead of
being added to the pull request under review.

### How this was counted

| Number | Source |
| -- | -- |
| Pull requests, times | GitHub API, `pulls?state=all`; `merged_at` minus `created_at`, including the time as a draft |
| Reviewer asked for changes | A red review status, or a review comment that asks for changes. Read one by one, because 13 pull requests have only the comment |
| Red verdicts | Statuses `qa`, `ai-review` and `security-review` with the state `failure` on the commits of merged pull requests. A commit shared by two pull requests counts for the first. This is a minimum: findings sent as comments, and commits later rewritten, are missing |
| Size | Changed lines without tests, lock files, generated routes and demo content; documentation and configuration count |
| Deploys, backups | Runs of `deploy.yml` and `backup.yml`; releases from the GitHub API |
| Issues | All issues of the Linear project, by status |

Cost is not listed, because neither GitHub nor Linear records it.

## What went wrong

**A pull request merged itself before anybody reviewed it (13 December).** PR #20 was merged
57 seconds after it was opened. Automatic merging was on, but the check that waits for reviews was
not yet required. The late review found two real bugs, which PR #21 fixed. The check became
required the same day.

**Agents could not post their verdicts (13 December).** The cloud environment refuses that kind of
GitHub call. PR #23 added a small workflow that posts the verdict on an agent's behalf.

**Reviewing the conveyor took too long (14 December).** Each security round on PR #44 found another
way for a session to reach the owner's account, because both ran as the same Linux user. We patched
one hole after another before fixing the cause: sessions now run as a separate user (PR #46). It
also broke our own limit of two fix rounds. That evening Ivan approved a simpler mode: at most two
review rounds and two threads at once.

**The first backup failed, and so did the first restore (14 December).** The backup could not read
the sign-in accounts (PR #38). Then the rehearsal could not restore the file it had made (PR #41).
Without the rehearsal we would have found out during an emergency.

**The conveyor stood still until 23 December.** Its set-up failed on the real computer in ways that
the tests had not shown (PR #51). Then the Linear tools it calls were renamed, and it could not see
any issue (PR #56).

**Scheduled clean-up ran far too rarely.** GitHub started the hourly job 33 times in nine days
instead of about 220. PR #71 lets the app do a small clean-up itself between those runs.

**Deploys failed after PR #77 (23 December).** A new piece of the API made Vercel leave the website
out of the build. The deploy workflow noticed and stopped, so visitors kept the old version while
two deploys failed. PR #81 fixed the setting and added a test for it. The gap behind it remains:
no check on a pull request builds the app the way production does.

**The API ran on the wrong side of the Atlantic until 24 December.** Vercel put it in Washington by
default, while the database is in Frankfurt, and each request opens a new database connection. No
check or review noticed; it came up when Ivan said that loading was slow. A request that only asks the
database for a sign of life took 1.1 seconds from the United States, and 0.25 after PR #91.

## Known limits

- **The required checks are not tied to one trusted app** (DRO-90). Somebody who can already push to
  this repository could imitate them. Ivan accepted this risk for the length of the project.
- **Agents still use Ivan's accounts** in Linear and partly in GitHub, so the names there do not
  show who acted. The handoff comments do.
- **Browser tests do not run on pull requests** (DRO-49). They run during a deploy and by hand.
- **Some planned parts are missing:** automatic release notes (DRO-79), a generated API client,
  comparison of screenshots, and error tracking in the app (DRO-126).
- **The automatic fix stage of the conveyor has not repaired a real task yet.** It ran once, for
  DRO-31, and its fix was refused as described above. No task has had a red review verdict.
- **The conveyor needs Ivan's computer to be on.** It also stops until he confirms any change to the
  code it checks, even an unrelated one, and it cannot update a branch that falls behind
  `main`.
- **Reviews are done by models.** They miss things; the build problem above passed them.
