"""The steps the controller takes itself, as `gh` commands run with the bot's token.

Starting an agent is in `sessions.py`.
"""

from __future__ import annotations

import os
import subprocess

from merge_policy.controller.steps import Action, Issue, Step

NEEDS_HUMAN = "needs-human"
AGENT_BRANCH = "agent/dro-"  # the local conveyor uses `dro-*`, so the two never meet
COMMENT = """**The controller stopped here: {reason}.**

Nothing happens to this pull request until the label `needs-human` is removed.
"""


class ActionError(RuntimeError):
    """GitHub refused the step. The next run looks at the state again and retries."""


def commands(step: Step, repo: str, number: int, sha: str) -> list[list[str]]:
    """What to run for a step; nothing for a step the controller leaves to others.

    The commit is named wherever GitHub accepts it, so that a push in between makes the command
    fail instead of applying a decision about older code. `gh pr ready` has no such option, and
    needs none: a ready pull request still has to pass the gate.
    """
    pr = ["--repo", repo, str(number)]
    issue = f"repos/{repo}/issues/{number}"
    match step.action:
        case Action.UPDATE_BRANCH:
            path = f"repos/{repo}/pulls/{number}/update-branch"
            return [["api", "-X", "PUT", path, "-f", f"expected_head_sha={sha}"]]
        case Action.MARK_READY:
            return [["pr", "ready", *pr]]
        case Action.ENABLE_AUTO_MERGE:  # the same command as in auto-merge.yml
            return [["pr", "merge", "--auto", "--squash", "--match-head-commit", sha, *pr]]
        case Action.CALL_HUMAN:
            # The label comes first: it stops the next run, so the comment cannot repeat.
            comment = COMMENT.format(reason=step.reason)
            return [
                ["api", f"{issue}/labels", "-f", f"labels[]={NEEDS_HUMAN}"],
                ["api", f"{issue}/comments", "-f", f"body={comment}"],
            ]
        case _:
            return []


def gh(command: list[str], token: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed commands, no shell
            ["gh", *command],  # noqa: S607 - the runner's own gh
            env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "GH_TOKEN": token},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ActionError(type(exc).__name__) from exc
    if done.returncode:
        raise ActionError(done.stderr.strip()[:300])
    return done.stdout.strip()


def act(step: Step, repo: str, number: int, sha: str, token: str) -> bool:
    """Take the step; False if there was nothing for the controller to do."""
    todo = commands(step, repo, number, sha)
    for command in todo:
        gh(command, token)
    return bool(todo)


def open_pull(issue: Issue, repo: str, token: str) -> None:
    """Claim an issue: a branch with one empty commit and a draft pull request for it.

    From here on the pull request holds the whole state of the task. If this stops half-way, the
    next run finds no pull request and does it again.
    """
    base = f"repos/{repo}"
    main = gh(["api", f"{base}/commits/main", "--jq", ".sha, .commit.tree.sha"], token)
    sha, tree = main.split()
    fields = [f"-ftree={tree}", f"-fparents[]={sha}", f"-fmessage=chore: start DRO-{issue.number}"]
    commit = gh(["api", f"{base}/git/commits", *fields, "--jq", ".sha"], token)
    branch = f"{AGENT_BRANCH}{issue.number}"
    try:
        gh(["api", f"{base}/git/refs", f"-fref=refs/heads/{branch}", f"-fsha={commit}"], token)
    except ActionError as exc:
        if "already exists" not in str(exc):
            raise
    title = f"chore: {issue.title} [DRO-{issue.number}]"
    body = (
        f"Issue: [DRO-{issue.number}](https://linear.app/showzy-v2/issue/DRO-{issue.number}). "
        "An agent writes the change; until then this pull request is empty."
    )
    draft = [
        "-Fdraft=true",
        "-fbase=main",
        f"-fhead={branch}",
        f"-ftitle={title}",
        f"-fbody={body}",
    ]
    gh(["api", f"{base}/pulls", *draft], token)
