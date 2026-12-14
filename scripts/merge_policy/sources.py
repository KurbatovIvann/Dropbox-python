"""Collect the facts about a PR from the GitHub REST API and the Linear GraphQL API."""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from merge_policy.decide import PullRequestFacts, Status
from merge_policy.policy import ChangedFile

ISSUE_REF = re.compile(r"\bDRO-(\d+)\b", re.IGNORECASE)
LINEAR_API = "https://api.linear.app/graphql"
LINEAR_QUERY = (
    "query($id: String!) { issue(id: $id) { labels { nodes { name parent { name } } } } }"
)


class SourceError(RuntimeError):
    """A fact could not be read; the policy fails closed."""


def _request(url: str, token: str, body: dict[str, Any] | None = None, auth: str = "") -> Any:
    """GET (or POST `body`) JSON. `auth` replaces the GitHub bearer header (Linear API keys)."""
    if not url.startswith("https://"):
        raise SourceError(f"refusing non-HTTPS URL {url}")
    req = urllib.request.Request(  # noqa: S310 - scheme checked above
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": auth or f"Bearer {token}",
            # Linear answers 406 to GitHub's media type, so plain JSON for anything else.
            "Accept": "application/json" if auth else "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "dbx-merge-policy",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            return json.load(resp)
    except OSError as exc:
        raise SourceError(f"{url}: {exc}") from exc


@dataclass
class GitHub:
    repo: str
    token: str
    api: str = "https://api.github.com"

    def get(self, path: str) -> Any:
        return _request(f"{self.api}/repos/{self.repo}/{path}", self.token)

    def get_all(self, path: str) -> list[Any]:
        """Page through a list endpoint (`--paginate` is unreliable, so page by number)."""
        sep = "&" if "?" in path else "?"
        items: list[Any] = []
        for page in range(1, 31):
            batch = self.get(f"{path}{sep}per_page=100&page={page}")
            items.extend(batch)
            if len(batch) < 100:  # noqa: PLR2004
                return items
        raise SourceError(f"{path}: more than 3000 items")

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return _request(f"{self.api}/repos/{self.repo}/{path}", self.token, body)

    def post_status(self, sha: str, state: str, description: str, target_url: str) -> None:
        body = {
            "state": state,
            "context": "merge-policy",
            "description": description,
            "target_url": target_url or None,
        }
        _request(f"{self.api}/repos/{self.repo}/statuses/{sha}", self.token, body)


def code_owners(codeowners: Path) -> frozenset[str]:
    """Individual owners (`@login`) named in CODEOWNERS; teams (`@org/team`) are skipped."""
    owners = set()
    for line in codeowners.read_text(encoding="utf-8").splitlines():
        for token in line.split("#", 1)[0].split()[1:]:
            if token.startswith("@") and "/" not in token:
                owners.add(token[1:].lower())
    return frozenset(owners)


def issue_ref(pr: dict[str, Any]) -> str | None:
    """The Linear issue named in the PR title (`[DRO-n]`), else in the head branch name."""
    for text in (pr.get("title") or "", pr["head"]["ref"]):
        if m := ISSUE_REF.search(text):
            return f"DRO-{m.group(1)}"
    return None


def linear_labels(issue: str, api_key: str) -> frozenset[str]:
    """The issue's labels; labels in the `risk` group come back as `risk:<name>`."""
    if not api_key:
        raise SourceError(f"LINEAR_API_KEY is not set, cannot read the labels of {issue}")
    data = _request(LINEAR_API, "", {"query": LINEAR_QUERY, "variables": {"id": issue}}, api_key)
    node = (data.get("data") or {}).get("issue")
    if node is None:
        raise SourceError(f"Linear issue {issue} not found: {data.get('errors')}")
    labels = set()
    for label in node["labels"]["nodes"]:
        group = (label.get("parent") or {}).get("name", "")
        name = label["name"].lower()
        labels.add(f"risk:{name}" if group.lower() == "risk" else name)
    return frozenset(labels)


def latest_statuses(
    gh: GitHub, sha: str, trusted: frozenset[str] = frozenset()
) -> dict[str, Status]:
    """The newest status per context. With `trusted`, only statuses those logins posted count,
    and they are filtered BEFORE picking the newest: any workflow can post a newer status with
    its own token, which must not hide the bot's verdict (DRO-90)."""
    latest: dict[str, Status] = {}
    for s in gh.get_all(f"commits/{sha}/statuses"):  # newest first
        creator = (s.get("creator") or {}).get("login", "")
        if trusted and creator not in trusted:
            continue
        latest.setdefault(s["context"], Status(s["state"], creator))
    return latest


def approvers(gh: GitHub, number: int, sha: str) -> frozenset[str]:
    last: dict[str, dict[str, Any]] = {}
    for review in gh.get_all(f"pulls/{number}/reviews"):  # oldest first
        if review["state"] != "COMMENTED" and review.get("user"):
            last[review["user"]["login"].lower()] = review
    return frozenset(
        login for login, r in last.items() if r["state"] == "APPROVED" and r.get("commit_id") == sha
    )


def collect(  # noqa: PLR0913 - one argument per fact source
    gh: GitHub,
    pr: dict[str, Any],
    owners: frozenset[str],
    linear_key: str,
    paused: bool,
    *,
    trusted: frozenset[str] = frozenset(),
) -> PullRequestFacts:
    number, sha = pr["number"], pr["head"]["sha"]
    files = [
        ChangedFile(f["filename"], f["status"], f.get("previous_filename"))
        for f in gh.get_all(f"pulls/{number}/files")
    ]
    labels = {label["name"].lower() for label in pr.get("labels", [])}
    if issue := issue_ref(pr):
        labels |= linear_labels(issue, linear_key)
    return PullRequestFacts(
        files=files,
        labels=frozenset(labels),
        statuses=latest_statuses(gh, sha, trusted),
        author=pr["user"]["login"].lower(),
        approvers=approvers(gh, number, sha),
        code_owners=owners,
        auto_merge_enabled=pr.get("auto_merge") is not None,
        agents_paused=paused,
    )
