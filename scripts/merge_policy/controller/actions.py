"""The steps the controller takes itself, as `gh` commands run with the bot's token.

Starting an agent is not here yet: those steps are only reported.
"""

from __future__ import annotations

import os
import subprocess

from merge_policy.controller.steps import Action, Step

NEEDS_HUMAN = "needs-human"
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


def act(step: Step, repo: str, number: int, sha: str, token: str) -> bool:
    """Take the step; False if there was nothing for the controller to do."""
    todo = commands(step, repo, number, sha)
    for command in todo:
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
            raise ActionError(f"{step.action} failed: {type(exc).__name__}") from exc
        if done.returncode:
            raise ActionError(f"{step.action} failed: {done.stderr.strip()[:300]}")
    return bool(todo)
