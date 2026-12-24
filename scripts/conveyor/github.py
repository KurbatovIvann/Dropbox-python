"""GitHub, through the owner's `gh`: pull requests, statuses, comments and the kill switch."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Protocol

from conveyor.config import Config
from conveyor.errors import HostError
from conveyor.pulls import (
    SHA,
    VERDICT_CONTEXTS,
    AgentPull,
    latest_statuses,
    parse_pulls,
    policy_tiers,
)

# Authors whose PR reviews and comments the Steward reads (ADR-002: write access only).
WRITE_ACCESS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
FINDINGS_LIMIT = 24_000
# Vercel's comment on a PR links the branch preview: [Preview](https://<alias>.vercel.app).
PREVIEW_LINK = re.compile(r"\[Preview\]\((https://[a-z0-9-]{1,100}\.vercel\.app)/?\)")
VERCEL_BOT = "vercel[bot]"
PAGE = 100
MAX_DESCRIPTION = 140  # GitHub's limit for a commit status description


class GitHub(Protocol):
    """What the stages ask GitHub."""

    def paused_variable(self) -> bool: ...
    def pull_request_url(self, branch: str) -> str | None: ...
    def agent_pulls(self) -> list[AgentPull]: ...
    def pr_head(self, number: int) -> str: ...
    def check_runs(self, sha: str) -> list[dict[str, Any]]: ...
    def pr_findings(self, number: int, sha: str) -> str: ...
    def wait_preview(self, pr: AgentPull) -> str | None: ...
    def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None: ...
    def add_label(self, number: int, label: str) -> None: ...
    def mark_ready(self, pr: AgentPull) -> None: ...


class GitHubCli:
    """`run` runs a command as the owner and returns its output, or raises HostError."""

    def __init__(self, cfg: Config, run: Callable[..., str]) -> None:
        self._repo = cfg.repo
        self._pr_wait_s = cfg.pr_wait_s
        self._preview_wait_s = cfg.preview_wait_s
        self._run = run

    def paused_variable(self) -> bool:
        """Repo variable AGENTS_PAUSED. Any failure, a missing variable included, means paused."""
        try:
            value = self._run(
                "gh", "api", f"repos/{self._repo}/actions/variables/AGENTS_PAUSED",
                "--jq", ".value",
            )  # fmt: skip
        except (HostError, OSError, subprocess.TimeoutExpired):
            return True
        return value.strip().lower() != "false"

    def pull_request_url(self, branch: str) -> str | None:
        """The PR for `branch`. The agent-pr relay opens it about a minute after the push."""
        owner = self._repo.split("/", 1)[0]
        deadline = time.monotonic() + self._pr_wait_s
        while True:
            try:
                url = self._run(
                    "gh", "api", f"repos/{self._repo}/pulls?state=all&head={owner}:{branch}",
                    "--jq", ".[0].html_url // empty",
                ).strip()  # fmt: skip
            except (HostError, OSError, subprocess.TimeoutExpired):
                url = ""
            if url or time.monotonic() >= deadline:
                return url or None
            time.sleep(20)

    def _json(self, path: str) -> object:
        try:
            return json.loads(self._run("gh", "api", path))
        except ValueError as exc:
            raise HostError("GitHub answered something that is not JSON") from exc

    def _pages(self, path: str, max_pages: int) -> list[object] | None:
        """All items of a paged list endpoint (`per_page=100`), or None if it has more than
        `max_pages` pages. Pages explicitly: `--paginate` can stop after the first page."""
        items: list[object] = []
        for page in range(1, max_pages + 1):
            batch = self._json(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
            if not isinstance(batch, list):
                raise HostError("GitHub answered something that is not a list")
            items += batch
            if len(batch) < PAGE:
                return items
        return None

    def agent_pulls(self) -> list[AgentPull]:
        """Open agent PRs (`dro-*` branches of this repository into main) with the latest
        commit status per context on each HEAD and the changed paths. Read with the owner's
        `gh`. Statuses are paged in full: re-posted verdicts pile up on one HEAD."""
        repo = self._repo
        items = self._pages(f"repos/{repo}/pulls?state=open&base=main", 5) or []
        pulls = []
        for pr in parse_pulls(items, repo):  # type: ignore[arg-type]
            statuses = self._pages(f"repos/{repo}/commits/{pr.sha}/statuses", 20)
            if statuses is None:
                raise HostError("too many statuses on a pull request head")
            # GitHub lists at most 3000 files; more (or none listed) leaves them unknown.
            files = self._pages(f"repos/{repo}/pulls/{pr.number}/files", 29)
            # A rename counts under both names (a move out of a critical path, review of #47).
            paths = None if files is None else tuple(
                str(f.get(key, ""))
                for f in files
                if isinstance(f, dict)
                for key in ("filename", "previous_filename")
                if f.get(key)
            )  # fmt: skip
            found = latest_statuses(statuses)  # type: ignore[arg-type]
            tiers = policy_tiers(statuses)  # type: ignore[arg-type]
            pulls.append(replace(pr, statuses=found, files=paths, policy_tiers=tiers))
        return pulls

    def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None:
        """Ask the agent-status relay to post a verdict as the bot (merge-policy reads it)."""
        if not SHA.fullmatch(sha) or context not in VERDICT_CONTEXTS:
            raise HostError("bad sha or status context")
        if state not in {"success", "failure"} or len(description) > MAX_DESCRIPTION:
            raise HostError("bad status state or description")
        self._run(
            "gh", "api", "-X", "POST", f"repos/{self._repo}/dispatches",
            "-f", "event_type=agent-status", "-f", f"client_payload[sha]={sha}",
            "-f", f"client_payload[context]={context}", "-f", f"client_payload[state]={state}",
            "-f", f"client_payload[description]={description}",
        )  # fmt: skip

    def add_label(self, number: int, label: str) -> None:
        self._run(
            "gh", "api", "-X", "POST", f"repos/{self._repo}/issues/{number}/labels",
            "-f", f"labels[]={label}",
        )  # fmt: skip

    def _preview_ready(self, sha: str) -> bool:
        statuses = self._pages(f"repos/{self._repo}/commits/{sha}/statuses", 20) or []
        vercel = latest_statuses(statuses).get("Vercel")  # type: ignore[arg-type]
        return bool(vercel and vercel.creator == VERCEL_BOT and vercel.state == "success")

    def _preview_link(self, number: int) -> str | None:
        comments = self._json(f"repos/{self._repo}/issues/{number}/comments?per_page=100")
        for comment in reversed(comments if isinstance(comments, list) else []):
            if (comment.get("user") or {}).get("login") != VERCEL_BOT:
                continue
            if m := PREVIEW_LINK.search(str(comment.get("body") or "")):
                return m.group(1)
        return None

    def wait_preview(self, pr: AgentPull) -> str | None:
        """The preview URL once Vercel reports a successful deployment of the PR's HEAD, or
        None after `preview_wait_s`. The link is the branch alias from Vercel's PR comment."""
        deadline = time.monotonic() + self._preview_wait_s
        while True:
            try:
                if self._preview_ready(pr.sha) and (url := self._preview_link(pr.number)):
                    return url
            except (HostError, OSError, subprocess.TimeoutExpired):
                pass
            if time.monotonic() >= deadline:
                return None
            time.sleep(30)

    def pr_head(self, number: int) -> str:
        """The PR's HEAD sha right now (it may have moved since `agent_pulls`)."""
        sha = self._run("gh", "api", f"repos/{self._repo}/pulls/{number}", "--jq", ".head.sha")
        if not SHA.fullmatch(sha.strip()):
            raise HostError("GitHub gave no head sha for the pull request")
        return sha.strip()

    def mark_ready(self, pr: AgentPull) -> None:
        """Draft → ready for review (GraphQL; the local `gh` allows it)."""
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,100}", pr.node_id):
            raise HostError("bad pull request node id")
        self._run(
            "gh", "api", "graphql", "-f", f"id={pr.node_id}", "-f",
            "query=mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
            " { pullRequest { isDraft } } }",
        )  # fmt: skip

    def _list(self, path: str, key: str = "") -> list[dict[str, Any]]:
        """`gh api` GET of `repos/<repo>/<path>` whose answer (or its `key`) must be a JSON
        list of objects; anything else reads as empty."""
        data = self._json(f"repos/{self._repo}/{path}")
        if key and isinstance(data, dict):
            data = data.get(key)
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Check runs on one commit (first 100; the CI here has about a dozen)."""
        return self._list(f"commits/{sha}/check-runs?per_page=100", "check_runs")

    def pr_findings(self, number: int, sha: str) -> str:
        """What the Steward must fix, read with the owner's `gh`: the red verdicts' and red
        checks' descriptions, check-run annotations, and the reviews and comments of people
        with write access (ADR-002). Capped; for the session prompt only."""
        parts = [
            f"status {s.get('context')}: {s.get('description')}"
            for s in self._list(f"commits/{sha}/status", "statuses")
            if s.get("state") in {"failure", "error"}
        ]
        for run in self.check_runs(sha):
            if run.get("conclusion") not in {"failure", "timed_out"}:
                continue
            parts.append(f"check {run.get('name')}: {run.get('conclusion')}")
            annotations = self._list(f"check-runs/{int(run.get('id') or 0)}/annotations")
            parts += [
                f"  {a.get('path')}:{a.get('start_line')}: {a.get('message')}"
                for a in annotations[:20]
            ]
        for kind, path in (
            ("review", f"pulls/{number}/reviews"),
            ("review comment", f"pulls/{number}/comments"),
            ("comment", f"issues/{number}/comments"),
        ):
            for item in self._list(f"{path}?per_page=100"):
                if item.get("author_association") not in WRITE_ACCESS or not item.get("body"):
                    continue
                where = f" on {item.get('path')}:{item.get('line')}" if item.get("path") else ""
                parts.append(f"{kind}{where} ({item.get('state', '')}):\n{item['body']}")
        text = "\n\n".join(parts) or "(no findings were found)"
        return text[-FINDINGS_LIMIT:]  # the newest findings come last
