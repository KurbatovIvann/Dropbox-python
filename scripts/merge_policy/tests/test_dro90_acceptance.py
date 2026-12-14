"""DRO-90 acceptance tests (QA, ADR-010): written from the spec, no network.

Done when: "merge-policy and the review statuses are posted by a dedicated GitHub App" and
"a workflow on a feature branch cannot satisfy required checks". Locally that means: (1) the
checked-in policy counts review statuses from the bot only, also when other creators post on the
same commit; (2) the workflows that hold the bot key run only from main (environment `agent-bot`,
no branch-controlled trigger) and no other workflow can mint the bot's token.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from merge_policy.decide import PullRequestFacts, decide
from merge_policy.policy import ChangedFile, Policy, Tier
from merge_policy.sources import GitHub, latest_statuses

ROOT = Path(__file__).resolve().parents[3]
POLICY = Policy.load(ROOT / "policy" / "tiers.yml")
WORKFLOWS = ROOT / ".github" / "workflows"
BOT = "dropbox-python-agent[bot]"
OWNER = "kurbatovivann"
# Identities a workflow on a feature branch (or a person) can post a status with.
FORGERS = ["github-actions[bot]", "KurbatovIvann", OWNER, "dropbox-python-agent", "someone[bot]"]
SHA = "a" * 40

FILES = {
    Tier.LOW: [ChangedFile("docs/guide.md")],
    Tier.MEDIUM: [ChangedFile("backend/dbx/services/folders.py")],
    Tier.HIGH: [ChangedFile("backend/dbx/services/auth.py")],
    Tier.CRITICAL: [ChangedFile(".github/workflows/deploy.yml")],
}
REVIEWS = ("ai-review", "qa", "security-review")
KEY = "secrets.AGENT_APP_PRIVATE_KEY"
BOT_WORKFLOWS = {"merge-policy.yml", "auto-merge.yml", "agent-pr.yml", "agent-status.yml"}
# Triggers that run the workflow file from the pushed branch rather than from main.
BRANCH_TRIGGERS = {"push", "pull_request", "pull_request_target", "pull_request_review",
                   "pull_request_review_comment", "merge_group", "workflow_call"}  # fmt: skip


class FakeGitHub(GitHub):
    def __init__(self, statuses: list[dict[str, Any]]) -> None:
        super().__init__("o/r", "t")
        self.statuses = statuses

    def get_all(self, path: str) -> list[Any]:
        assert path == f"commits/{SHA}/statuses"
        return self.statuses


def status(context: str, state: str, login: str) -> dict[str, Any]:
    return {"context": context, "state": state, "creator": {"login": login}}


def evaluate(tier: Tier, newest_first: list[dict[str, Any]]) -> str:
    """The real path: statuses as the API lists them (newest first), then the decision."""
    statuses = latest_statuses(FakeGitHub(newest_first), SHA, POLICY.trusted_status_creators)
    facts = PullRequestFacts(
        files=FILES[tier],
        statuses=statuses,
        author=OWNER,  # critical: owner-authored, so only the reviews gate the result
        code_owners=frozenset({OWNER}),
    )
    return decide(POLICY, facts).state


# ---------------------------------------------------------------- policy: only the bot counts


def test_policy_trusts_exactly_the_bot() -> None:
    assert POLICY.trusted_status_creators == frozenset({BOT})


@pytest.mark.parametrize("tier", list(Tier))
@pytest.mark.parametrize("forger", FORGERS)
def test_forged_review_statuses_do_not_satisfy_any_tier(tier: Tier, forger: str) -> None:
    forged = [status(c, "success", forger) for c in REVIEWS]
    assert evaluate(tier, forged) == "pending"


@pytest.mark.parametrize("tier", list(Tier))
def test_bot_review_statuses_satisfy_every_tier(tier: Tier) -> None:
    assert evaluate(tier, [status(c, "success", BOT) for c in REVIEWS]) == "success"


@pytest.mark.parametrize("tier", list(Tier))
def test_forged_success_cannot_mask_the_bots_failed_review(tier: Tier) -> None:
    """The bot failed one review; a workflow then posts `success` for it with its own token.
    A failed review blocks (ADR-003), so the PR must not become mergeable. Shown for qa, which
    is not required at tier low: a missing status there does not hold the PR on its own."""
    newest_first = [
        status("qa", "success", "github-actions[bot]"),  # forged, newer
        status("ai-review", "success", BOT),
        status("security-review", "success", BOT),
        status("qa", "failure", BOT),  # the real verdict, older
    ]
    assert evaluate(tier, newest_first) != "success"


# ---------------------------------------------------------------- workflows: bot key on main only


def workflows() -> dict[str, dict[Any, Any]]:
    return {p.name: yaml.safe_load(p.read_text()) for p in sorted(WORKFLOWS.glob("*.y*ml"))}


def triggers(wf: dict[Any, Any]) -> set[str]:
    on = wf.get(True, wf.get("on"))  # PyYAML reads the key `on` as True
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    return set(on or {})


def test_only_the_bot_workflows_reference_the_bot_key() -> None:
    users = {name for name, _ in workflows().items() if KEY in (WORKFLOWS / name).read_text()}
    assert users == BOT_WORKFLOWS


def test_only_the_bot_workflows_mint_an_app_token() -> None:
    minting = {
        p.name for p in WORKFLOWS.glob("*.y*ml") if "create-github-app-token" in p.read_text()
    }
    assert minting <= BOT_WORKFLOWS


@pytest.mark.parametrize("name", sorted(BOT_WORKFLOWS))
def test_every_job_using_the_bot_key_runs_in_agent_bot(name: str) -> None:
    jobs = workflows()[name]["jobs"]
    using = {j: job for j, job in jobs.items() if KEY in yaml.safe_dump(job)}
    assert using, f"{name}: no job uses the bot key"
    for job_name, job in using.items():
        env = job.get("environment")
        env_name = env.get("name") if isinstance(env, dict) else env
        assert env_name == "agent-bot", f"{name}:{job_name} uses the key outside agent-bot"


@pytest.mark.parametrize("name", sorted(BOT_WORKFLOWS))
def test_bot_workflows_have_no_branch_controlled_trigger(name: str) -> None:
    """Every trigger runs main's copy of the file (workflow_run, status, schedule,
    repository_dispatch, workflow_dispatch gated by the environment's branch policy)."""
    assert not (triggers(workflows()[name]) & BRANCH_TRIGGERS)


@pytest.mark.parametrize("name", sorted(BOT_WORKFLOWS))
def test_bot_workflows_default_to_no_permissions(name: str) -> None:
    assert workflows()[name].get("permissions") == {}


@pytest.mark.parametrize("name", sorted(BOT_WORKFLOWS - {"agent-status.yml"}))
def test_workflow_run_bot_workflows_listen_to_the_relay_only(name: str) -> None:
    wf: dict[Any, Any] = workflows()[name]
    on: dict[str, Any] = wf.get(True) or wf["on"]
    assert on["workflow_run"]["workflows"] == ["bot-relay-trigger"]


def test_merge_policy_and_auto_merge_run_mains_code() -> None:
    for name in ("merge-policy.yml", "auto-merge.yml"):
        for job in workflows()[name]["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    ref = step.get("with", {}).get("ref", "")
                    assert ref == "${{ github.event.repository.default_branch }}", name


def test_merge_policy_is_posted_with_the_bot_token() -> None:
    job = workflows()["merge-policy.yml"]["jobs"]["evaluate"]
    post = next(s for s in job["steps"] if "--post" in str(s.get("run", "")))
    assert post["env"]["GITHUB_TOKEN"] == "${{ steps.app.outputs.token }}"  # noqa: S105
    mint = next(s for s in job["steps"] if s.get("id") == "app")
    assert mint["with"]["permission-statuses"] == "write"


def test_agent_status_never_relays_merge_policy_or_ci_checks() -> None:
    text = (WORKFLOWS / "agent-status.yml").read_text()
    assert 'case "$CONTEXT" in ai-review|qa|security-review) ;;' in text


def test_relay_trigger_has_no_permissions_secrets_or_event_data() -> None:
    path = WORKFLOWS / "bot-relay-trigger.yml"
    wf = yaml.safe_load(path.read_text())
    assert wf["name"] == "bot-relay-trigger"
    assert wf.get("permissions") == {}
    for job in wf["jobs"].values():
        assert job.get("permissions", {}) == {}
        assert "environment" not in job
    body = yaml.safe_dump(wf["jobs"])
    assert "secrets." not in body
    assert "${{" not in body
    assert {"pull_request", "push"} <= triggers(wf)


@pytest.mark.parametrize("name", ["merge-policy.yml", "auto-merge.yml", "agent-pr.yml"])
def test_bot_workflows_keep_concurrency_on_the_job(name: str) -> None:
    """Review of PR #49, I2: a workflow-level group lets a run whose job is skipped (the push
    run of bot-relay-trigger, our own `status`) cancel or replace the real one."""
    wf = workflows()[name]
    assert "concurrency" not in wf
    assert any("concurrency" in job for job in wf["jobs"].values())
