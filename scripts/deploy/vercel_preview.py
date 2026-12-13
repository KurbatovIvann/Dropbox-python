"""Build Vercel previews only for PRs that are ready or labelled `preview` (DRO-50).

Vercel Hobby allows 100 deployments a day, and every push to any branch used to start one.
A build cancelled by the Ignored Build Step still counts toward that quota (Vercel docs, "Project
settings > Ignored Build Step"), so skipping inside the build saves nothing. Instead
`vercel.json` turns git deployments off for every branch (`git.deploymentEnabled: false`;
production deploys only through GitHub Actions anyway, ADR-007), and this script creates the
previews that are due:

    python -m deploy.vercel_preview trigger   # .github/workflows/preview-trigger.yml

It runs after a PR into main is opened, reopened, pushed to, marked ready or labelled. It asks
the Vercel API for a git deployment of the PR's HEAD when the PR is open and either not a draft
or labelled `preview`, unless that commit already has a live deployment. It never sets a target,
so it can only create previews.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

PREVIEW_LABEL = "preview"
GITHUB_API = "https://api.github.com"
VERCEL_API = "https://api.vercel.com"
# Deployment states that mean "this commit already has (or is getting) a preview".
LIVE_STATES = frozenset({"QUEUED", "INITIALIZING", "BUILDING", "READY"})
TIMEOUT_S = 30

Getter = Callable[[str], Any]


class ApiError(RuntimeError):
    """An HTTP call failed or returned something unexpected."""


def http_json(
    url: str,
    headers: Mapping[str, str] | None = None,
    body: Mapping[str, Any] | None = None,
) -> Any:
    """GET (or POST `body`) and decode JSON. Only HTTPS; errors never echo the query string."""
    if not url.startswith("https://"):
        raise ApiError(f"refusing non-HTTPS URL {url}")
    req = urllib.request.Request(  # noqa: S310 - scheme checked above
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "dbx-vercel-preview",
            **(headers or {}),
        },
        method="POST" if body is not None else "GET",
    )
    where = f"{req.get_method()} {url.split('?', maxsplit=1)[0]}"
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise ApiError(f"{where}: HTTP {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise ApiError(f"{where}: {exc}") from exc


def github_getter(token: str) -> Getter:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    return lambda path: http_json(f"{GITHUB_API}/{path}", headers)


def wants_preview(pr: Mapping[str, Any]) -> bool:
    """The one rule: an open PR that is not a draft, or that carries the label `preview`."""
    if pr.get("state") != "open":
        return False
    if pr.get("draft") is False:
        return True
    labels = pr.get("labels") or []
    return any(isinstance(lb, dict) and lb.get("name") == PREVIEW_LABEL for lb in labels)


def open_prs(get: Getter, repo: str, branch: str) -> list[dict[str, Any]]:
    """Open PRs into main whose head is `branch` of this repository (never a fork)."""
    owner = repo.split("/", maxsplit=1)[0]
    query = urllib.parse.urlencode(
        {"state": "open", "base": "main", "head": f"{owner}:{branch}", "per_page": 100}
    )
    prs = get(f"repos/{repo}/pulls?{query}")
    if not isinstance(prs, list):
        raise ApiError("GitHub returned no PR list")
    return [p for p in prs if isinstance(p, dict)]


class Vercel:
    def __init__(self, token: str, team_id: str, project_id: str) -> None:
        self.headers = {"Authorization": f"Bearer {token}"}
        self.team_id = team_id
        self.project_id = project_id

    def _url(self, path: str, **params: str) -> str:
        return f"{VERCEL_API}/{path}?{urllib.parse.urlencode({'teamId': self.team_id, **params})}"

    def deployments_for(self, sha: str) -> list[dict[str, Any]]:
        url = self._url("v7/deployments", projectId=self.project_id, sha=sha, limit="20")
        data = http_json(url, self.headers)
        deployments = data.get("deployments") if isinstance(data, dict) else None
        if not isinstance(deployments, list):
            raise ApiError("Vercel returned no deployment list")
        return [d for d in deployments if isinstance(d, dict)]

    def deploy(self, repo_id: str, branch: str, sha: str) -> dict[str, Any]:
        # No `target`: the API makes it a preview. Never production.
        body = {
            "name": self.project_id,
            "project": self.project_id,
            "gitSource": {"type": "github", "repoId": repo_id, "ref": branch, "sha": sha},
        }
        result = http_json(self._url("v13/deployments"), self.headers, body)
        if not isinstance(result, dict):
            raise ApiError("Vercel returned no deployment")
        return result


def _state(deployment: Mapping[str, Any]) -> str:
    return str(deployment.get("state") or deployment.get("readyState") or "")


def trigger(env: Mapping[str, str], get: Getter, vercel: Vercel | None) -> str:
    """Start a preview for the PR's HEAD if it wants one and has none. Returns a summary."""
    repo, branch, sha = env["GITHUB_REPOSITORY"], env["HEAD_BRANCH"], env["HEAD_SHA"]
    prs = [p for p in open_prs(get, repo, branch) if wants_preview(p)]
    if not prs:
        return (
            f"No open PR for {branch} is ready or labelled {PREVIEW_LABEL}: no preview. "
            f"Mark the PR ready or add the label {PREVIEW_LABEL} to build one."
        )
    current = [p for p in prs if (p.get("head") or {}).get("sha") == sha]
    if not current:
        return f"{branch} moved past {sha[:7]}; the run for the newer commit builds it."
    if vercel is None:
        raise ApiError("VERCEL_TOKEN is not available to this job: no preview started")
    live = [d for d in vercel.deployments_for(sha) if _state(d) in LIVE_STATES]
    if live:
        return f"Commit {sha[:7]} already has preview {live[0].get('url')}: nothing to do."
    created = vercel.deploy(env["REPO_ID"], branch, sha)
    return f"Started preview {created.get('url')} for PR #{current[0].get('number')} at {sha[:7]}."


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["trigger"]:
        print("usage: python -m deploy.vercel_preview trigger", file=sys.stderr)
        return 2
    token = os.environ.get("VERCEL_TOKEN", "")
    vercel = (
        Vercel(token, os.environ["VERCEL_ORG_ID"], os.environ["VERCEL_PROJECT_ID"])
        if token
        else None
    )
    try:
        summary = trigger(os.environ, github_getter(os.environ["GITHUB_TOKEN"]), vercel)
    except ApiError as exc:
        print(f"::error title=preview-trigger::{exc}")
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
