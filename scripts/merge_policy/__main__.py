"""CLI used by .github/workflows/merge-policy.yml and auto-merge.yml.

    python -m merge_policy evaluate --pr 12 [--post]   # one PR
    python -m merge_policy evaluate --sha <sha> --post # open PRs whose HEAD is <sha>
    python -m merge_policy evaluate --all-open --post  # every open PR into main
    python -m merge_policy tier --pr 12                # prints low|medium|high|critical

Environment: GITHUB_REPOSITORY, GITHUB_TOKEN, LINEAR_API_KEY, AGENTS_PAUSED, and the
GITHUB_SERVER_URL / GITHUB_RUN_ID pair for the status link.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from merge_policy.decide import Decision, compute_tier, decide
from merge_policy.policy import Policy
from merge_policy.sources import GitHub, SourceError, code_owners, collect

ROOT = Path(__file__).resolve().parents[2]


def _evaluate(gh: GitHub, policy: Policy, pr: dict[str, Any]) -> Decision:
    owners = code_owners(ROOT / ".github" / "CODEOWNERS")
    paused = os.environ.get("AGENTS_PAUSED", "").lower() == "true"
    linear_key = os.environ.get("LINEAR_API_KEY", "")
    facts = collect(gh, pr, owners, linear_key, paused, trusted=policy.trusted_status_creators)
    return decide(policy, facts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="merge_policy")
    parser.add_argument("command", choices=["evaluate", "tier"])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--pr", type=int)
    target.add_argument("--sha")
    target.add_argument("--all-open", action="store_true")
    parser.add_argument("--post", action="store_true", help="post the merge-policy status")
    parser.add_argument("--policy", type=Path, default=ROOT / "policy" / "tiers.yml")
    args = parser.parse_args(argv)

    gh = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    policy = Policy.load(args.policy)
    if args.pr:
        prs = [gh.get(f"pulls/{args.pr}")]
    elif args.sha:
        prs = [p for p in gh.get(f"commits/{args.sha}/pulls") if p["state"] == "open"]
    else:
        prs = gh.get_all("pulls?state=open&base=main")

    run_url = ""
    if run_id := os.environ.get("GITHUB_RUN_ID"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        run_url = f"{server}/{gh.repo}/actions/runs/{run_id}"

    for pr in prs:
        if pr["base"]["ref"] != "main" or pr["state"] != "open":
            continue
        if args.command == "tier":
            owners = code_owners(ROOT / ".github" / "CODEOWNERS")
            facts = collect(
                gh, pr, owners, os.environ.get("LINEAR_API_KEY", ""), paused=False,
                trusted=policy.trusted_status_creators,
            )  # fmt: skip
            print(compute_tier(policy, facts)[0])
            continue
        try:
            decision = _evaluate(gh, policy, pr)
            state, description = decision.state, decision.description
        except SourceError as exc:  # fail closed
            state, description = "failure", f"Cannot evaluate: {exc}"[:140]
        print(json.dumps({"pr": pr["number"], "state": state, "description": description}))
        if args.post:
            gh.post_status(pr["head"]["sha"], state, description, run_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
