"""Release gate and version tag for production deploys (ADR-007 step 3, DRO-78).

    python -m deploy.release check     # deploy.yml job `release-gate`, before any migration
    python -m deploy.release publish   # deploy.yml job `tag`, after a successful release

`check` lists the pull requests merged into main since the last release (all merged PRs before
the first one) and fails if any of them is tier critical without a Code Owner approval on its
merged HEAD. A release counts only if this workflow published its GitHub Release, its tag still
points at the commit the Release recorded, and a deploy.yml run on main succeeded on it, so
a hand-made or moved tag cannot skip PRs.

Before DRO-3 agents open PRs under the code owner's own account and GitHub does not let an
author approve their own PR, so a critical PR merged by a code owner also passes: the human merge
is the gate (ADR-003, H2). The tier comes from `scripts/merge_policy` (paths in policy/tiers.yml,
PR labels and the Linear issue's risk labels), the same code that gates the merge, so there is
one definition of "critical". Anything that cannot be read fails the check (fail closed):
production stays unchanged.

`check` also computes the next version: `v0.1.0` for the first release, then a minor bump if any
PR is a `feat` (or marked breaking with `!`), otherwise a patch bump. It writes `version` (empty
when nothing was merged since the last tag, e.g. a re-run of a released commit) and `prs` to
GITHUB_OUTPUT.

`publish` creates the tag on the deployed commit and a GitHub Release listing the PRs. deploy.yml
runs it only after the `deploy` job succeeded, so a failed or rolled-back release gets no tag. It
is idempotent: re-running it for a released commit does nothing.

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN, GITHUB_SHA; `check` also LINEAR_API_KEY; `publish`
also VERSION and PRS (the outputs of `check`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from merge_policy.decide import PullRequestFacts, compute_tier
from merge_policy.policy import ChangedFile, Policy, Tier
from merge_policy.sources import (
    GitHub,
    SourceError,
    approvers,
    code_owners,
    issue_ref,
    linear_labels,
)

ROOT = Path(__file__).resolve().parents[2]
RELEASE_TAG = re.compile(r"^v(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")
CONVENTIONAL = re.compile(r"^\s*(?P<type>[A-Za-z]+)(?:\([^)]*\))?(?P<bang>!)?:")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FIRST_VERSION = (0, 1, 0)
# The identity behind `github.token` in deploy.yml's `tag release` job.
RELEASE_AUTHOR = "github-actions[bot]"
DEPLOY_WORKFLOW = "deploy.yml"
COMPARE_PAGE = 100
MAX_COMPARE_PAGES = 30

Version = tuple[int, int, int]


class ReleaseError(RuntimeError):
    """The release must not go ahead."""


@dataclass(frozen=True)
class MergedPR:
    number: int
    title: str
    author: str
    merged_by: str
    head_sha: str

    @classmethod
    def from_api(cls, pr: dict[str, Any]) -> MergedPR:
        return cls(
            number=int(pr["number"]),
            title=str(pr.get("title") or ""),
            author=str((pr.get("user") or {}).get("login", "")),
            merged_by=str((pr.get("merged_by") or {}).get("login", "")),
            head_sha=str(pr["head"]["sha"]),
        )


# ---------------------------------------------------------------- versions


def parse_tag(name: str) -> Version | None:
    m = RELEASE_TAG.match(name)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def release_tags(releases: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Tag name -> deployed commit of the GitHub Releases this workflow published (`publish`).

    Anyone with contents write can push or move a `vX.Y.Z` tag, including agents acting under
    the owner's account, and the newest release is the gate's lower bound: a hand-made or moved
    tag would skip every PR before it. So only a non-draft Release authored by RELEASE_AUTHOR
    counts, and its commit is the `target_commitish` that `publish` recorded (a full sha), not
    wherever the tag points now. `latest_release` fails if the two disagree.
    """
    out: dict[str, str] = {}
    for r in releases:
        target = str(r.get("target_commitish") or "")
        author = (r.get("author") or {}).get("login")
        published = not r.get("draft") and not r.get("prerelease")
        if author == RELEASE_AUTHOR and published and SHA_RE.match(target):
            out[str(r["tag_name"])] = target
    return out


def latest_release(
    tags: Iterable[dict[str, Any]], trusted: dict[str, str]
) -> tuple[str, str] | None:
    """(name, deployed sha) of the highest `vX.Y.Z` release in `trusted`; other tags are ignored.

    A trusted release whose tag now points at another commit was tampered with: fail closed.
    """
    best: tuple[Version, str, str] | None = None
    for tag in tags:
        name = tag["name"]
        if name not in trusted:
            continue
        if tag["commit"]["sha"] != trusted[name]:
            raise ReleaseError(
                f"tag {name} was moved off the commit its Release recorded; a human must check it"
            )
        version = parse_tag(name)
        if version is not None and (best is None or version > best[0]):
            best = (version, name, trusted[name])
    return (best[1], best[2]) if best else None


def deployed_by_workflow(gh: GitHub, sha: str) -> bool:
    """Whether a run of deploy.yml on main deployed `sha` and succeeded.

    Ties a release baseline to a real deploy, so a Release that some other workflow run created
    as RELEASE_AUTHOR does not move the baseline. A workflow on another branch can forge a
    Release or a GitHub Deployment through the REST API, but not a successful run of this
    workflow file on main. A later deploy of another commit does not change the run's result
    (unlike a GitHub Deployment, which turns `inactive`).
    """
    runs = gh.get(
        f"actions/workflows/{DEPLOY_WORKFLOW}/runs?head_sha={sha}&branch=main&status=success"
    )
    return any(
        r.get("head_sha") == sha
        and r.get("head_branch") == "main"
        and r.get("path") == f".github/workflows/{DEPLOY_WORKFLOW}"
        and r.get("event") in {"push", "workflow_dispatch"}
        and r.get("conclusion") == "success"
        for r in runs.get("workflow_runs", [])
    )


def is_minor(title: str) -> bool:
    """A `feat` or a breaking change (`type!:`) makes a minor release."""
    m = CONVENTIONAL.match(title)
    if m is None:
        return False
    return m["type"].lower() == "feat" or bool(m["bang"])


def next_version(previous: Version | None, titles: Iterable[str]) -> Version:
    if previous is None:
        return FIRST_VERSION
    major, minor, patch = previous
    if any(is_minor(t) for t in titles):
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def tag_name(version: Version) -> str:
    return "v{}.{}.{}".format(*version)


# ---------------------------------------------------------------- merged PRs


def compare_commits(gh: GitHub, base: str, head: str) -> list[str]:
    """Commits reachable from `head` and not from `base`, paged (the API caps each page)."""
    shas: list[str] = []
    for page in range(1, MAX_COMPARE_PAGES + 1):
        data = gh.get(f"compare/{base}...{head}?per_page={COMPARE_PAGE}&page={page}")
        if page == 1:
            status = data.get("status")
            if status in {"behind", "identical"}:
                return []  # nothing new: a re-run of a released (or older) commit
            if status != "ahead":
                raise ReleaseError(
                    f"the last release tag is not an ancestor of {head[:12]} ({status})"
                )
        batch = [c["sha"] for c in data.get("commits", [])]
        shas.extend(batch)
        if len(shas) >= int(data.get("total_commits", 0)) or not batch:
            return shas
    raise ReleaseError(f"more than {MAX_COMPARE_PAGES * COMPARE_PAGE} commits since the last tag")


def pr_of_commit(gh: GitHub, sha: str, in_range: frozenset[str]) -> int:
    """The PR into main that brought `sha`; a commit without one fails closed.

    A squash or merge commit is the PR's `merge_commit_sha`. A rebase merge puts every commit of
    the PR on main, but `merge_commit_sha` names only the last one, so a commit also counts when
    its merged PR's `merge_commit_sha` is in the same release range (`in_range`).
    """
    for pr in gh.get(f"commits/{sha}/pulls"):
        if (
            pr.get("merged_at")
            and pr["base"]["ref"] == "main"
            and pr["merge_commit_sha"] in in_range
        ):
            return int(pr["number"])
    raise ReleaseError(
        f"commit {sha[:12]} on main was not merged through a pull request in this release"
    )


def merged_since(gh: GitHub, base: str | None, head: str) -> list[dict[str, Any]]:
    """Full PR objects merged into main since `base` (every merged PR when `base` is None)."""
    if base is None:
        closed = gh.get_all("pulls?state=closed&base=main&sort=created&direction=asc")
        numbers = [int(p["number"]) for p in closed if p.get("merged_at")]
    else:
        shas = compare_commits(gh, base, head)
        in_range = frozenset(shas)
        numbers = [pr_of_commit(gh, sha, in_range) for sha in shas]
    return [gh.get(f"pulls/{n}") for n in sorted(set(numbers))]


# ---------------------------------------------------------------- the gate


def pr_tier(gh: GitHub, policy: Policy, pr: dict[str, Any], linear_key: str) -> tuple[Tier, str]:
    """The PR's tier as merge-policy computes it: paths, PR labels and Linear risk labels."""
    files = [
        ChangedFile(f["filename"], f["status"], f.get("previous_filename"))
        for f in gh.get_all(f"pulls/{pr['number']}/files")
    ]
    labels = {label["name"].lower() for label in pr.get("labels", [])}
    if issue := issue_ref(pr):
        labels |= linear_labels(issue, linear_key)
    return compute_tier(policy, PullRequestFacts(files=files, labels=frozenset(labels)))


def approval(gh: GitHub, pr: MergedPR, owners: frozenset[str]) -> str | None:
    """How a critical PR was approved, or None if it was not."""
    if pr.merged_by.lower() in owners:
        return f"merged by code owner {pr.merged_by}"
    if approved := approvers(gh, pr.number, pr.head_sha) & owners:
        return "approved on HEAD by " + ", ".join(sorted(approved))
    return None


@dataclass(frozen=True)
class GateResult:
    previous: str  # last release tag, or "" before the first release
    version: str  # next tag, or "" when nothing was merged since `previous`
    prs: list[MergedPR]
    lines: list[str]  # one human-readable line per PR
    violations: list[str]


def gate(
    gh: GitHub, policy: Policy, owners: frozenset[str], head: str, linear_key: str
) -> GateResult:
    last = latest_release(gh.get_all("tags"), release_tags(gh.get_all("releases")))
    if last and not deployed_by_workflow(gh, last[1]):
        raise ReleaseError(
            f"release {last[0]} has no successful deploy.yml run on main for its commit; "
            "a human must check it"
        )
    raw = merged_since(gh, last[1] if last else None, head)
    prs, lines, violations = [], [], []
    for item in raw:
        pr = MergedPR.from_api(item)
        prs.append(pr)
        tier, reason = pr_tier(gh, policy, item, linear_key)
        if tier is not Tier.CRITICAL:
            lines.append(f"#{pr.number}: {tier}")
            continue
        how = approval(gh, pr, owners)
        lines.append(f"#{pr.number}: critical ({reason}), {how or 'NOT approved'}")
        if how is None:
            violations.append(
                f"PR #{pr.number} is tier critical ({reason}) but has no Code Owner approval "
                "on its merged HEAD and was not merged by a code owner"
            )
    previous = parse_tag(last[0]) if last else None
    version = tag_name(next_version(previous, (p.title for p in prs))) if prs or not last else ""
    return GateResult(last[0] if last else "", version, prs, lines, violations)


# ---------------------------------------------------------------- publish


def release_notes(prs: Iterable[MergedPR], sha: str) -> str:
    lines = [f"Deployed commit {sha}.", "", "Pull requests in this release:", ""]
    lines += [f"- #{p.number} {p.title} (@{p.author})" for p in prs]
    return "\n".join(lines) + "\n"


def publish(gh: GitHub, version: str, sha: str, prs: list[MergedPR]) -> str:
    """Create tag `version` on `sha` and its GitHub Release; returns what happened."""
    wanted = parse_tag(version)
    if wanted is None:
        raise ReleaseError(f"not a release tag: {version!r}")
    if not SHA_RE.match(sha):
        raise ReleaseError("GITHUB_SHA is not a full commit sha")
    tags = gh.get_all("tags")
    for tag in tags:
        if tag["name"] == version and tag["commit"]["sha"] != sha:
            raise ReleaseError(f"{version} already exists on another commit")
    releases = gh.get_all("releases")
    last = latest_release(tags, release_tags(releases))
    newest = parse_tag(last[0]) if last else None
    if last and newest is not None and last[0] != version and newest >= wanted:
        raise ReleaseError(f"{version} is not newer than the latest release {last[0]}")
    if version in release_tags(releases):
        return f"{version} is already released; nothing to do"
    gh.post(
        "releases",
        {
            "tag_name": version,
            "target_commitish": sha,
            "name": version,
            "body": release_notes(prs, sha),
            "make_latest": "true",
        },
    )
    return f"tagged {sha[:12]} as {version} and published the GitHub Release"


# ---------------------------------------------------------------- CLI


def _safe(text: str) -> str:
    """Keep workflow-command output to plain characters (paths come from PRs)."""
    return re.sub(r"[^A-Za-z0-9 #@.,:;/()_+=-]", "?", text)[:300]


def _append(env_name: str, text: str) -> None:
    if path := os.environ.get(env_name):
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(text)


def _check(gh: GitHub) -> int:
    head = os.environ["GITHUB_SHA"]
    policy = Policy.load(ROOT / "policy" / "tiers.yml")
    owners = code_owners(ROOT / ".github" / "CODEOWNERS")
    try:
        result = gate(gh, policy, owners, head, os.environ.get("LINEAR_API_KEY", ""))
    except (SourceError, ReleaseError) as exc:
        print(f"::error title=release gate::{_safe(str(exc))}; production unchanged")
        return 1
    since = result.previous or "the first commit (no release tag yet)"
    summary = [f"### Release gate: {len(result.prs)} PR(s) since {since}", ""]
    summary += [f"- {_safe(line)}" for line in result.lines]
    _append("GITHUB_STEP_SUMMARY", "\n".join(summary) + "\n")
    for line in result.lines:
        print(_safe(line))
    if result.violations:
        for v in result.violations:
            print(f"::error title=release gate::{_safe(v)}; production unchanged")
        return 1
    prs = json.dumps([asdict(p) for p in result.prs], separators=(",", ":"))
    _append("GITHUB_OUTPUT", f"version={result.version}\nprevious={result.previous}\nprs={prs}\n")
    what = f"next release {result.version}" if result.version else "no new PRs: no new tag"
    print(f"::notice title=release gate::{len(result.prs)} PR(s) since {since}; {what}")
    return 0


def _publish(gh: GitHub) -> int:
    try:
        prs = [MergedPR(**p) for p in json.loads(os.environ.get("PRS") or "[]")]
        print(publish(gh, os.environ.get("VERSION", ""), os.environ["GITHUB_SHA"], prs))
    except (SourceError, ReleaseError, TypeError, ValueError) as exc:
        print(f"::error title=release tag::{_safe(str(exc))}")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deploy.release")
    parser.add_argument("command", choices=["check", "publish"])
    args = parser.parse_args(argv)
    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    return _check(gh) if args.command == "check" else _publish(gh)


if __name__ == "__main__":
    sys.exit(main())
