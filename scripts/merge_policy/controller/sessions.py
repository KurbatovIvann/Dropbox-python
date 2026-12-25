"""Start a Claude cloud session for one job, at most once per attempt.

The order matters. The record comes first, so that a crash or a doubled event cannot start a second
session: at worst nothing starts and the next attempt comes after RUN_LIMIT.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from http.client import HTTPException

from merge_policy.controller.actions import ActionError, gh
from merge_policy.controller.sources import RUN_CONTEXT, Job
from merge_policy.controller.steps import Action, Step

FIRE = "https://api.anthropic.com/v1/claude_code/routines/{routine}/fire"
JOBS = {
    Action.START_AUTHOR: "author",
    Action.START_REVIEW: "review",
    Action.START_REPAIR: "repair",
}
NOT_STARTED = 503  # with the 4xx codes: the API says for certain that no session exists


class RefusedError(ActionError):
    """No session was started. The usual reason is the usage limit."""


def _reason(error: urllib.error.HTTPError) -> str:
    """What the API says about a refusal. 400 alone can mean a paused task or a bad request."""
    try:
        return str(json.loads(error.read())["error"]["message"])[:200]
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return "no reason given"


def fire(routine: str, token: str, text: str) -> None:
    token = token.strip()
    if not token.isascii() or not token.isprintable():  # the library would quote it in its error
        raise RefusedError("AGENT_FIRE_TOKEN holds characters that a token cannot have")
    request = urllib.request.Request(  # noqa: S310 - a constant https address
        FIRE.format(routine=routine),
        data=json.dumps({"text": text}).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "experimental-cc-routine-2026-04-01",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
            answer.read()
    except urllib.error.HTTPError as exc:
        kind = RefusedError if exc.code < 500 or exc.code == NOT_STARTED else ActionError  # noqa: PLR2004
        raise kind(f"the session was not started: HTTP {exc.code}, {_reason(exc)}") from exc
    except (OSError, HTTPException) as exc:  # it may have started, so the record stays
        raise ActionError(f"no answer about the session: {type(exc).__name__}") from exc


def job_text(step: Step, job: Job) -> str:
    """The payload. Its fields are named in the prompt of the scheduled task."""
    lines = [
        f"job: {JOBS[step.action]}",
        f"pull_request: {job.number}",
        f"branch: {job.branch}",
        f"head: {job.sha}",
        f"attempt: {step.attempt}",
        f"reason: {step.reason}",
        "issue:",
        job.issue_text,
    ]
    return "\n".join(lines)


def start(step: Step, repo: str, job: Job, bot_token: str) -> None:
    def record(state: str, text: str) -> None:
        path = f"repos/{repo}/statuses/{job.sha}"
        fields = {"context": RUN_CONTEXT, "state": state, "description": text}
        gh(["api", path, *(f"-f{k}={v}" for k, v in fields.items())], bot_token)

    if step.fix_round:
        label = f"labels[]=fix-round-{step.fix_round}"
        gh(["api", f"repos/{repo}/issues/{job.number}/labels", "-f", label], bot_token)
    run = f"{step.action}, attempt {step.attempt}"
    record("pending", run)
    try:
        fire(os.environ["AGENT_ROUTINE_ID"], os.environ["AGENT_FIRE_TOKEN"], job_text(step, job))
    except RefusedError:
        record("error", f"refused {run}")
        raise
