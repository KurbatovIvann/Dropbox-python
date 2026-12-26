# How the work is done

Agents write the code, test it, review it and put it into production. The process around them
exists to answer one question: when is it safe to let them do that without a person looking?

This page shows the path of a task, how far it runs without a person, what stops a bad change, the
numbers, and what went wrong. It describes 26 December 2026, 09:25 UTC.

## The path of a task

```mermaid
flowchart TD
    issue["Issue in Linear, approved and labelled agent-cloud"] --> claim["Controller opens an empty draft pull request"]
    claim --> author["Author session: code and tests"]
    author --> ci["CI: lint, types, tests, security"]
    ci -- red --> repair["Repair session, at most two rounds"]
    ci -- green --> review["Review session: acceptance tests, code, security"]
    review -- "asks for changes" --> repair --> ci
    review -- approves --> gate["merge-policy: is this enough for the risk?"]
    gate -- "low, medium or high risk: automatic" --> main["Merged to main"]
    gate -- "critical: code owner's authority" --> main
    main --> staged["Deployed without visitors and tested"]
    staged -- passes --> live["Visitors get it, tests run again, 10 minutes of watching"]
    staged -- fails --> old["Old version keeps running"]
    live -- passes --> tag["Version tag and release"]
    live -- fails --> back["Back to the last good version"]
    repair -. "no rounds left, or no progress" .-> human["Label needs-human: a person decides"]
```

Linear holds the specifications, the issues and the decisions. It is a private workspace, so ask Ivan
for a look. The code, the rules for agents and all runs are in this repository.

## The pipeline

The [controller](../scripts/merge_policy/README.md#controller) is a small program in GitHub Actions,
not a model. GitHub wakes it after each CI run, review verdict or merge. It reads the real state of
the issue and the pull request, takes **one** next step and remembers nothing, so after a lost event
or a crash the next run simply starts from the facts again.

The steps that need thinking go to Claude sessions in the cloud. Each one is an author, a reviewer or a
repairer, starts without the memory of the others, does one job by
[these instructions](../.claude/cloud-worker.md) and ends. After two rounds of repair, or two sessions
without a result, the controller calls a person.

### Why it replaced the first one

The first pipeline, the ["conveyor"](../scripts/conveyor), runs on Ivan's computer. It took two real
tasks and **neither got from start to merge without help**. The agents did their part: both tasks
had three green reviews. What failed was around them.

| The conveyor | The controller |
| -- | -- |
| Agents run on Ivan's computer, so most of the code isolates them from his files and keys | Each agent gets a fresh cloud machine |
| Stops until Ivan confirms any change in shared scripts, even an unrelated one: 54 of 87 passes ended there | Runs only what is merged to `main` |
| A failed push ends the task | A failed step is tried again, then a person is called |
| Reviews code before CI is green, and cannot update a branch that falls behind `main` | Reviews only green code, and updates the branch itself |
| 3,600 lines without tests | 900 lines without tests |

The conveyor is still in the repository and still installed. It takes issues with another label, so the
two do not collide. Its removal is planned; the decision is Ivan's.

### The trials

On 25 and 26 December the pipeline got ten small tasks from the backlog: fixes and missing tests, up to
about 250 added lines each. **All ten were merged without a person's help, in 11 to 22 minutes each.**

| Pull requests | Minutes | Sessions |
| -- | -- | -- |
| [#117](https://github.com/KurbatovIvann/Dropbox-python/pull/117), [#121](https://github.com/KurbatovIvann/Dropbox-python/pull/121), [#122](https://github.com/KurbatovIvann/Dropbox-python/pull/122), [#124](https://github.com/KurbatovIvann/Dropbox-python/pull/124), [#131](https://github.com/KurbatovIvann/Dropbox-python/pull/131), [#132](https://github.com/KurbatovIvann/Dropbox-python/pull/132), [#133](https://github.com/KurbatovIvann/Dropbox-python/pull/133) | 11, 11, 14, 12, 15, 15, 11 | Author and reviewer |
| [#123](https://github.com/KurbatovIvann/Dropbox-python/pull/123), [#126](https://github.com/KurbatovIvann/Dropbox-python/pull/126), [#129](https://github.com/KurbatovIvann/Dropbox-python/pull/129) | 18, 22, 17 | The same and a repair |

The minutes run from opening to merge; for #117, #132 and #133, which had to wait, from the start of
their first session.

"Without help" is about the tasks. The pipeline itself still needed care: Ivan set up the access and
approved the trial, agents fixed several faults of the controller between the tasks, and after the
daily limit had stopped the queue for almost a day, an agent restarted it by hand.

### What we broke on purpose

| Fault | What happened |
| -- | -- |
| A mistake in the code, so a check is red (#123) | A repair session took it out and left the tests alone |
| An unrelated change in another file (#126) | The review found it, a repair session took it out |
| A conflict with `main` in the same lines (#129) | A repair session kept both changes. It also showed that GitHub does not wake the controller on a conflict. PR #130 fixes that, but no real conflict has tested the fix yet |
| Three identical events at once | Only one session started |
| The daily limit of sessions is used up (#132) | No new session started, and the run's page said why |

All three repairs in the trials came from these faults. We did not kill a running session: that case has
only unit tests. So has an outage of Linear.

## Who decides what

| Decision | Who |
| -- | -- |
| Goal, scope, budget, technology, how much autonomy agents get | Ivan. Eleven decision records (ADRs) in Linear hold the main choices |
| Approving a specification | Ivan by design. From 23 December the coordinating agent did it, after Ivan had answered seven questions about scope and authority and handed this over |
| How risky a change is | A [script](../scripts/merge_policy/README.md), from the [paths it touches](../policy/tiers.yml). Labels can only raise the result |
| Whether the code is good enough | An agent session that did not write it |
| Merging a low, medium or high risk change | Automatic, once the required checks and reviews are green |
| Merging a critical change (deploys, agent rules, CI, the merge policy itself) | Ivan by design. From the evening of 13 December agents also did it on his behalf, with his permission |
| Deploying and rolling back | The [deploy workflow](../.github/workflows/deploy.yml). Agents do not deploy by hand |
| Secrets, sign-ins and paid services | Ivan only |

**Most of the product was not built by the pipeline.** A coordinating agent split the work and started a
cloud thread for each piece, and a standing reviewer thread checked the pull requests. That is quick
too: on 24 December Ivan wrote at 10:57 UTC that waiting was not shown, that it was unclear where an
upload goes, and what search covers. Five pull requests (#91 to #95) answered that, and the last one was
released at 12:12, 75 minutes later.

## What stops a bad change

- **Fast feedback.** Hooks check each file an agent edits, and refuse edits to `.env` files, generated
  code and migrations that already ran.
- **The author does not review.** A reviewer starts without the author's context and follows
  [REVIEW.md](../REVIEW.md). One session gives all three verdicts, so three green statuses mean one
  independent reader, not three.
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

Counted with the GitHub API on 26 December 2026 at 09:25 UTC.

- 133 pull requests were opened: 1 is open, 11 were closed without a merge and 121 were merged, on 13, 14
  and 23 to 26 December. The median time from opening to merge is 14 minutes.
- 102 of the 121 have review statuses. 18 of the other 19 are from the first day, before the statuses worked.
- Reviewers gave a red status on 18 of the 121. More were sent back in comments, which this does not count.
- 42 of the 121 changed more than 400 lines without tests, lock files and generated code. That is above our
  own guideline.
- 97 deploy runs: 69 passed, with a median of 14 minutes, and 20 were cancelled because a newer merge
  replaced them. 8 failed: six before visitors got the new version, and two only in the step that adds the
  version tag, after a deploy that had passed.
- 60 releases since 14 December, from v0.1.0 to v0.23.14.
- The automatic return to an older version has not been needed in production. Switching back was tried by
  hand on 13 December.

## What went wrong

**A pull request merged itself before anybody reviewed it (13 December).** PR #20 was merged
57 seconds after it was opened. Automatic merging was on, but the check that waits for reviews was
not yet required. The late review found two real bugs, which PR #21 fixed. The check became
required the same day.

**The first backup failed, and so did the first restore (14 December).** The backup could not read
the sign-in accounts (PR #38). Then the rehearsal could not restore the file it had made (PR #41).
Without the rehearsal we would have found out during an emergency.

**The conveyor got stuck on a one-line fix (24 December).** Its second task had three green reviews and
a red lint check. The line to fix was in an existing test file, which the conveyor refuses to touch, and
the session that should have reported this crashed. The reviewer thread added the line and merged the
work as PR #89, so for that line the author and the reviewer were the same. This and the 54 stopped
passes led to the new pipeline.

**Deploys failed after PR #77 (23 December).** A new piece of the API made Vercel leave the website
out of the build. The deploy workflow noticed and stopped, so visitors kept the old version while
two deploys failed. PR #81 fixed the setting and added a test for it. The gap behind it remains:
no check on a pull request builds the app the way production does.

**The API ran on the wrong side of the Atlantic until 24 December.** Vercel put it in Washington by
default, while the database is in Frankfurt, and each request opens a new database connection. No
check or review noticed; it came up when Ivan said that loading was slow. A request that only asks the
database for a sign of life took 1.1 seconds from the United States, and 0.25 after PR #91.

## Known limits

- **Author and reviewer sessions share Ivan's GitHub identity.** An author session could technically post
  its own green review; only its instructions keep the roles apart. The names in GitHub do not show who acted.
- **The required checks are not tied to one trusted app** (DRO-90). Somebody who can already push to
  this repository could imitate them. Ivan accepted this risk for the length of the project.
- **Worker sessions get every connector of the project**, including write access to the production database
  and the hosting. Only their instructions forbid using any but Linear, and nobody has verified that none
  was used.
- **A session that dies may be noticed only after hours** (DRO-168). It causes no event in GitHub, so only
  a timer finds it. The timer is set to every 30 minutes, but GitHub ran it every 4 to 8 hours.
- **At most 20 sessions start in 24 hours**, about seven to ten small tasks. Ivan keeps this limit to
  protect his Claude subscription. When it is reached, the queue waits for the next event or a restart by
  hand.
- **Ten small tasks are a small sample.** Larger tasks have not been tried in the pipeline.
- **Browser tests do not run on pull requests** (DRO-49). They run during a deploy and by hand.
- **Some planned parts are missing:** automatic release notes (DRO-79), comparison of screenshots,
  and error tracking in the web app (DRO-126; the API has it).
- **Reviews are done by models.** They miss things, as the list above shows.
