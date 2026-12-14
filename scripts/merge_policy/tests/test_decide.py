"""Table tests for the merge-policy decision, one block per tier (ADR-003)."""

from pathlib import Path

from merge_policy.decide import Decision, PullRequestFacts, Status, decide, label_tier
from merge_policy.policy import ChangedFile, Policy, Tier

POLICY = Policy.load(Path(__file__).resolve().parents[3] / "policy" / "tiers.yml")
OWNER = "kurbatovivann"
BOT = "dropbox-python-agent[bot]"

LOW = [ChangedFile("docs/guide.md")]
MEDIUM = [ChangedFile("backend/dbx/services/folders.py")]
HIGH = [ChangedFile("backend/dbx/services/auth.py")]
CRITICAL = [ChangedFile(".github/workflows/deploy.yml")]


def ok(*names: str) -> dict[str, Status]:
    return {n: Status("success", BOT) for n in names}


def run(files: list[ChangedFile], **kw: object) -> Decision:
    facts = PullRequestFacts(files=files, author=BOT, code_owners=frozenset({OWNER}), **kw)  # type: ignore[arg-type]
    return decide(POLICY, facts)


def test_low_passes_with_ai_review() -> None:
    d = run(LOW, statuses=ok("ai-review"))
    assert (d.state, d.tier) == ("success", Tier.LOW)


def test_low_waits_for_ai_review() -> None:
    d = run(LOW)
    assert d.state == "pending"
    assert "waiting for ai-review" in d.description


def test_medium_needs_qa() -> None:
    assert run(MEDIUM, statuses=ok("ai-review")).state == "pending"
    assert run(MEDIUM, statuses=ok("ai-review", "qa")).state == "success"


def test_high_needs_security_review() -> None:
    d = run(HIGH, statuses=ok("ai-review", "qa"))
    assert (d.state, d.tier) == ("pending", Tier.HIGH)
    assert "security-review" in d.description
    assert run(HIGH, statuses=ok("ai-review", "qa", "security-review")).state == "success"


def test_pending_review_status_is_not_success() -> None:
    statuses = ok("ai-review") | {"qa": Status("pending", BOT)}
    assert run(MEDIUM, statuses=statuses).state == "pending"


def test_critical_needs_code_owner_approval() -> None:
    all_ok = ok("ai-review", "qa", "security-review")
    d = run(CRITICAL, statuses=all_ok)
    assert (d.state, d.tier) == ("pending", Tier.CRITICAL)
    assert "Code Owner" in d.description
    assert run(CRITICAL, statuses=all_ok, approvers=frozenset({"someone"})).state == "pending"
    assert run(CRITICAL, statuses=all_ok, approvers=frozenset({OWNER})).state == "success"


def test_critical_by_code_owner_account_still_needs_reviews() -> None:
    facts = PullRequestFacts(files=CRITICAL, author=OWNER, code_owners=frozenset({OWNER}))
    assert decide(POLICY, facts).state == "pending"
    facts = PullRequestFacts(
        files=CRITICAL,
        author=OWNER,
        code_owners=frozenset({OWNER}),
        statuses=ok("ai-review", "qa", "security-review"),
    )
    assert decide(POLICY, facts).state == "success"


def test_critical_never_auto_merges() -> None:
    d = run(
        CRITICAL,
        statuses=ok("ai-review", "qa", "security-review"),
        approvers=frozenset({OWNER}),
        auto_merge_enabled=True,
    )
    assert d.state == "failure"
    assert "never auto-merge" in d.description


def test_risk_label_raises_the_tier() -> None:
    d = run(LOW, labels=frozenset({"risk:high"}), statuses=ok("ai-review"))
    assert (d.state, d.tier) == ("pending", Tier.HIGH)
    assert "risk label" in d.description


def test_risk_label_never_lowers_the_tier() -> None:
    d = run(CRITICAL, labels=frozenset({"risk:low"}), statuses=ok("ai-review"))
    assert d.tier == Tier.CRITICAL


def test_label_tier() -> None:
    assert label_tier(frozenset({"risk:medium", "critical", "infra"})) == Tier.CRITICAL
    assert label_tier(frozenset({"chore", "agent-ready"})) is None


def test_failed_review_asks_for_a_fix_round() -> None:
    d = run(MEDIUM, statuses=ok("qa") | {"ai-review": Status("failure", BOT)})
    assert d.state == "failure"
    assert "fix round" in d.description


def test_failure_after_fix_round_2_asks_for_needs_human() -> None:
    d = run(
        MEDIUM,
        labels=frozenset({"fix-round-2"}),
        statuses=ok("ai-review") | {"qa": Status("error", BOT)},
    )
    assert d.state == "failure"
    assert "needs-human" in d.description


def test_failed_review_blocks_even_when_not_required() -> None:
    d = run(LOW, statuses=ok("ai-review") | {"security-review": Status("failure", BOT)})
    assert d.state == "failure"


def test_agents_paused_holds_everything() -> None:
    assert run(LOW, statuses=ok("ai-review"), agents_paused=True).state == "pending"


def test_untrusted_status_creator_is_ignored() -> None:
    strict = Policy(
        default=POLICY.default,
        rules=POLICY.rules,
        deleted_tests_tier=POLICY.deleted_tests_tier,
        deleted_tests=POLICY.deleted_tests,
        required_statuses=POLICY.required_statuses,
        trusted_status_creators=frozenset({BOT}),
    )
    facts = PullRequestFacts(files=LOW, statuses={"ai-review": Status("success", "someone")})
    assert decide(strict, facts).state == "pending"
    facts = PullRequestFacts(files=LOW, statuses={"ai-review": Status("success", BOT)})
    assert decide(strict, facts).state == "success"


def test_description_fits_github_limit() -> None:
    d = Decision("pending", "x" * 500, Tier.LOW)
    assert len(d.description) == 140


def test_repository_policy_counts_only_the_bots_statuses() -> None:
    """DRO-90: any workflow can post a status with its own token; only the bot's count."""
    assert POLICY.trusted_status_creators == frozenset({BOT})
    forged = {"ai-review": Status("success", "github-actions[bot]")}
    assert run(LOW, statuses=forged).state == "pending"
