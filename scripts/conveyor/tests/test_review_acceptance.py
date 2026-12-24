"""DRO-75 acceptance tests (QA, ADR-010): written from the issue's Done-when and the Phase 2 spec
on DRO-73, against the fake host, no network. One block per criterion."""

import re
from pathlib import Path

import pytest

import conveyor.__main__ as cli
from conveyor.config import Config
from conveyor.conveyor import Conveyor
from conveyor.errors import HostError
from conveyor.pulls import AgentPull, Verdict, parse_pull
from conveyor.review import is_test_path
from conveyor.state import RunLog, single_run

from .fakes import BOT, NEW_SHA, SHA, FakeHost, ok, pull, verdict

REPO = "KurbatovIvann/Dropbox-python"
QA_REVIEWER_SECURITY = ["role qa", "role reviewer", "role security"]


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


def run(cfg: Config, host: FakeHost, dry_run: bool = False) -> int:
    return Conveyor(cfg, host, RunLog(cfg.state_dir), lambda _line: None).run(dry_run)


def roles(host: FakeHost) -> list[str]:
    return [c for c in host.calls if c.startswith("role ")]


def find(cfg: Config, event: str, **fields: object) -> list[dict[str, object]]:
    return RunLog(cfg.state_dir).find(event, **fields)


def github_pull(**over: object) -> dict[str, object]:
    data: dict[str, object] = {
        "number": 12,
        "node_id": "PR_x",
        "state": "open",
        "draft": True,
        "base": {"ref": "main"},
        "head": {"ref": "dro-80-download", "sha": SHA, "repo": {"full_name": REPO}},
        "labels": [],
    }
    data.update(over)
    return data


# ------------------------------------------------------------------------------ criterion 1
# Given an open agent PR (branch dro-*) whose HEAD has no verdicts yet, When the conveyor runs,
# Then it runs QA, then Reviewer, then Security (tier high+) as separate `claude -p --agent
# <role>` sessions, each starting from a clean worktree at the PR's HEAD.


def test_c1_no_verdicts_runs_three_separate_role_sessions_in_order(
    cfg: Config, tmp_path: Path
) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier="high")])
    assert run(cfg, host) == 0
    assert roles(host) == QA_REVIEWER_SECURITY
    agents = [s.agent for s in host.sessions]
    assert agents == ["qa", "reviewer", "security"]
    # Separate sessions, each in its own worktree; none in the main checkout.
    cwds = [s.cwd for s in host.sessions]
    assert len(set(cwds)) == 3 and tmp_path not in cwds
    # The prompt names the HEAD sha the worktree is at.
    assert all(SHA in s.prompt for s in host.sessions)


def test_c1_each_worktree_is_created_at_head_before_and_removed_after_its_session(
    cfg: Config, tmp_path: Path
) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier="high")])
    run(cfg, host)
    seq = [c for c in host.calls if c.startswith(("pr_worktree", "remove", "role "))]
    assert seq == [
        "pr_worktree qa a", "role qa", "remove qa-dro-80-download",
        "pr_worktree review a", "role reviewer", "remove review-dro-80-download",
        "pr_worktree security a", "role security", "remove security-dro-80-download",
    ]  # fmt: skip


def test_c1_sessions_run_headless_with_the_role_agent(cfg: Config, tmp_path: Path) -> None:
    """The real host builds `claude -p <prompt> --agent <role>` for each review session."""
    host = FakeHost(tmp_path, pulls=[pull(tier="high")])
    run(cfg, host)
    for session in host.sessions:
        assert re.search(r"started by the conveyor \(DRO-75\)", session.prompt)
        assert session.max_turns == cfg.review_max_turns
        assert session.timeout_s == cfg.review_timeout_s


@pytest.mark.parametrize("tier", ["low", "medium"])
def test_c1_below_high_security_runs_too(cfg: Config, tmp_path: Path, tier: str) -> None:
    """Changed in review round 2 of #48 (Security S1): a merge-policy status is per commit and
    can be forged by another workflow run on the same sha, so Security runs on every tier.
    Done-when's "Security (tier high and above)" still holds: high and above always get it."""
    host = FakeHost(tmp_path, pulls=[pull(tier=tier)])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY


@pytest.mark.parametrize("tier", ["high", "critical"])
def test_c1_high_and_above_security_runs(cfg: Config, tmp_path: Path, tier: str) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier=tier)])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY


def test_c1_unknown_tier_counts_as_high(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier=None)])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY


def test_c1_risk_label_raises_the_tier_above_merge_policy(cfg: Config, tmp_path: Path) -> None:
    """Max wins: a `risk:high` label on a PR merge-policy rates medium still gets Security."""
    host = FakeHost(tmp_path, pulls=[pull(tier="medium", labels=frozenset({"risk:high"}))])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY


def test_c1_a_forged_merge_policy_tier_cannot_lower_the_tier(cfg: Config, tmp_path: Path) -> None:
    """A merge-policy status not posted by GitHub Actions is ignored: unknown tier → high."""
    statuses = {"merge-policy": Verdict("pending", "someone", "Tier low (path x): waiting")}
    pr = AgentPull(7, "PR_node", "dro-80-download", "DRO-80", SHA, True, frozenset(), statuses)
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY


def test_c1_verdicts_not_posted_by_the_relay_bot_do_not_count(cfg: Config, tmp_path: Path) -> None:
    """Only the relay's bot is trusted: a `success` posted by anyone else is not a verdict."""
    statuses = {
        "qa": Verdict("success", "KurbatovIvann"),
        "ai-review": Verdict("success", "KurbatovIvann"),
        "security-review": Verdict("success", "KurbatovIvann"),
        "merge-policy": Verdict("pending", "github-actions[bot]", "Tier high (path x): waiting"),
    }
    pr = AgentPull(7, "PR_node", "dro-80-download", "DRO-80", SHA, True, frozenset(), statuses)
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY
    assert "ready #7" not in host.calls


@pytest.mark.parametrize("state", ["pending", "error"])
def test_c1_pending_or_error_is_not_a_verdict(cfg: Config, tmp_path: Path, state: str) -> None:
    host = FakeHost(
        tmp_path, pulls=[pull(qa=state, ai_review="success", security_review="success")]
    )
    run(cfg, host)
    assert roles(host) == ["role qa"]


def test_c1_verdicts_are_relayed_as_the_three_contexts_on_head(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier="high")])
    run(cfg, host)
    assert [(d[0], d[1], d[2]) for d in host.dispatched] == [
        (SHA, "qa", "success"),
        (SHA, "ai-review", "success"),
        (SHA, "security-review", "success"),
    ]
    assert all(len(d[3]) <= 140 for d in host.dispatched)


def test_c1_only_agent_prs_from_dro_branches_of_the_repo_are_reviewed() -> None:
    assert parse_pull(github_pull(), REPO) is not None
    assert parse_pull(github_pull(head={"ref": "feature-x", "sha": SHA,
                                        "repo": {"full_name": REPO}}), REPO) is None  # fmt: skip
    fork = {"ref": "dro-80-download", "sha": SHA, "repo": {"full_name": "evil/Dropbox-python"}}
    assert parse_pull(github_pull(head=fork), REPO) is None
    assert parse_pull(github_pull(state="closed"), REPO) is None
    assert parse_pull(github_pull(base={"ref": "release"}), REPO) is None


def test_c1_reviewer_and_security_are_read_only_qa_pushes_only_tests(
    cfg: Config, tmp_path: Path
) -> None:
    """Writer ≠ reviewer: no role but QA may push, and QA only test paths."""
    host = FakeHost(tmp_path, pulls=[pull(tier="high")])
    run(cfg, host)
    reviewer, security = host.sessions[1], host.sessions[2]
    for session in (reviewer, security):
        assert "Edit" not in session.tools and "Write" not in session.tools
        assert not any(re.fullmatch(r"Bash\((git|make)(:\*)?\)|Bash\(git:\*\)", t)
                       for t in session.tools)  # fmt: skip
    assert len(host.allowed_paths) == 1  # only QA's commits are considered for a push
    assert is_test_path("scripts/conveyor/tests/test_x.py")
    assert is_test_path("backend/tests/test_files.py")
    assert is_test_path("web/e2e/files.spec.ts")
    assert not is_test_path("backend/dbx/api/files.py")
    assert not is_test_path("web/src/features/files/FileList.tsx")
    assert not is_test_path("backend/tests/../dbx/main.py")
    assert not is_test_path(".github/workflows/ci.yml")


# ------------------------------------------------------------------------------ criterion 2
# Given QA needs the preview, When the PR is a draft, Then the conveyor adds the `preview`
# label first (DRO-50) and QA runs against the preview URL.


def test_c2_draft_gets_preview_label_before_qa_and_qa_gets_the_url(
    cfg: Config, tmp_path: Path
) -> None:
    url = "https://dropbox-python-git-dro-80-x.vercel.app"
    host = FakeHost(tmp_path, pulls=[pull(draft=True)], preview=url)
    run(cfg, host)
    calls = host.calls
    assert calls.index("label #7 preview") < calls.index("wait_preview") < calls.index("role qa")
    qa = host.sessions[0]
    assert qa.agent == "qa"
    assert re.search(r"E2E_BASE_URL=" + re.escape(url), qa.prompt)
    # QA's sandbox may reach that preview host, and only QA's.
    assert qa.allowed_domains == ("dropbox-python-git-dro-80-x.vercel.app",)
    assert all(s.allowed_domains == () for s in host.sessions[1:])
    assert find(cfg, "preview_labelled", pr=7, sha=SHA)


def test_c2_label_is_added_once(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(draft=True, labels=frozenset({"preview"}))])
    run(cfg, host)
    assert not any(c.startswith("label ") for c in host.calls)
    assert re.search(r"E2E_BASE_URL=https://", host.sessions[0].prompt)


def test_c2_ready_pr_needs_no_label(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(draft=False)])
    run(cfg, host)
    assert not any(c.startswith("label ") for c in host.calls)


def test_c2_only_qa_waits_for_the_preview(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(draft=True)])
    run(cfg, host)
    assert host.calls.count("wait_preview") == 1


def test_c2_no_preview_qa_still_runs_locally(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(draft=True)], preview=None)
    run(cfg, host)
    qa = host.sessions[0]
    assert not re.search(r"E2E_BASE_URL=https://", qa.prompt)
    assert re.search(r"make e2e", qa.prompt)
    assert qa.allowed_domains == ()


# ------------------------------------------------------------------------------ criterion 3
# Given all required verdicts on HEAD are `success`, When the conveyor sees them, Then it marks
# the PR ready for review.


def test_c3_all_success_on_a_draft_marks_it_ready_without_sessions(
    cfg: Config, tmp_path: Path
) -> None:
    pr = pull(draft=True, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert "ready #7" in host.calls
    assert host.sessions == [] or all(
        not re.search(r"started by the conveyor \(DRO-75\)", s.prompt) for s in host.sessions
    )
    assert find(cfg, "marked_ready", pr=7, sha=SHA)


def test_c3_medium_tier_waits_for_security_too(cfg: Config, tmp_path: Path) -> None:
    """Changed in review round 2 of #48 (Security S1): Security runs on every tier."""
    pr = pull(draft=True, tier="medium", qa="success", ai_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert "ready #7" not in host.calls and roles(host) == ["role security"]


def test_c3_high_tier_is_not_ready_without_security(cfg: Config, tmp_path: Path) -> None:
    pr = pull(draft=True, tier="high", qa="success", ai_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert "ready #7" not in host.calls
    assert roles(host) == ["role security"]


def test_c3_a_pass_that_collects_the_last_verdict_marks_ready_on_the_next(
    cfg: Config, tmp_path: Path
) -> None:
    host = FakeHost(tmp_path, pulls=[pull(draft=True)])
    run(cfg, host)
    assert "ready #7" not in host.calls  # verdicts relayed, not yet seen on GitHub
    host.pulls = [pull(draft=True, qa="success", ai_review="success", security_review="success")]
    run(cfg, host)
    assert "ready #7" in host.calls


def test_c3_ready_pr_with_all_success_is_left_alone(cfg: Config, tmp_path: Path) -> None:
    pr = pull(draft=False, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    assert "ready #7" not in host.calls and roles(host) == []


# ------------------------------------------------------------------------------ criterion 4
# Given a verdict is `failure`, When the conveyor sees it, Then it hands the PR to the Steward
# stage and runs the roles again only after a new HEAD appears.


@pytest.mark.parametrize("failed", ["qa", "ai_review", "security_review"])
def test_c4_failure_goes_to_the_steward_and_no_role_reruns(
    cfg: Config, tmp_path: Path, failed: str
) -> None:
    states = {
        "qa": "success",
        "ai_review": "success",
        "security_review": "success",
        failed: "failure",
    }
    host = FakeHost(tmp_path, pulls=[pull(states=states)])
    for _ in range(3):  # repeated passes on the same HEAD
        run(cfg, host)
    assert roles(host) == []
    assert "ready #7" not in host.calls
    handed = find(cfg, "steward_needed", pr=7, sha=SHA)
    assert len(handed) == 1 and handed[0]["issue"] == "DRO-80"


def test_c4_failure_on_old_head_then_new_head_runs_all_roles_again(
    cfg: Config, tmp_path: Path
) -> None:
    red = pull(qa="success", ai_review="failure", security_review="success")
    host = FakeHost(tmp_path, pulls=[red])
    run(cfg, host)
    assert roles(host) == []
    host.pulls = [pull(sha=NEW_SHA)]  # the Steward pushed a fix: no statuses on the new HEAD
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY
    assert all(d[0] == NEW_SHA for d in host.dispatched)
    # Every role worktree is on the new HEAD. The Steward's own worktree (DRO-77) is opened on
    # the old red HEAD in the first pass, which is the hand-off this criterion asks for.
    role_trees = [c for c in host.calls if c.startswith("pr_worktree") and "steward" not in c]
    assert role_trees and all(c.endswith(" b") for c in role_trees)
    assert all(c.endswith(" a") for c in host.calls if c.startswith("pr_worktree steward"))


def test_c4_a_red_pr_does_not_block_new_work(cfg: Config, tmp_path: Path) -> None:
    """The Steward's PR waits; the pass goes on (to the pick)."""
    host = FakeHost(tmp_path, pulls=[pull(qa="failure", ai_review="success",
                                          security_review="success")])  # fmt: skip
    run(cfg, host)
    assert "pick" in host.calls


def test_c4_failed_verdict_from_a_role_is_relayed_as_failure(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], roles={"reviewer": verdict("failure")})
    run(cfg, host)
    assert [(d[1], d[2]) for d in host.dispatched] == [
        ("qa", "success"),
        ("ai-review", "failure"),
        ("security-review", "success"),
    ]


# ------------------------------------------------------------------------------ criterion 5
# Given HEAD changed after verdicts (Steward push or update-branch), When the conveyor runs,
# Then it re-runs the roles on the new HEAD.


def test_c5_green_verdicts_on_an_old_head_do_not_carry_over(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(qa="success", ai_review="success",
                                          security_review="success", draft=False)])  # fmt: skip
    run(cfg, host)
    assert roles(host) == []
    host.pulls = [pull(sha=NEW_SHA, draft=False)]  # update-branch moved HEAD
    run(cfg, host)
    assert roles(host) == QA_REVIEWER_SECURITY
    assert {d[0] for d in host.dispatched} == {NEW_SHA}


def test_c5_qa_test_commit_is_the_head_later_roles_review(cfg: Config, tmp_path: Path) -> None:
    """QA's pushed tests make a new HEAD; Reviewer and Security review it and their verdicts,
    and QA's, land on it (merge-policy reads HEAD only)."""
    host = FakeHost(tmp_path, pulls=[pull()], pushed_sha=NEW_SHA)
    run(cfg, host)
    assert "pr_worktree qa a" in host.calls
    assert "pr_worktree review b" in host.calls and "pr_worktree security b" in host.calls
    assert {d[0] for d in host.dispatched} == {NEW_SHA}


# ------------------------------------------------------------------------------ criterion 6
# The kill switch, lock and daily session cap from the pick stage apply.


def test_c6_kill_switch_at_start_runs_no_review(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, paused=[True], pulls=[pull()])
    assert run(cfg, host) == 0
    assert host.sessions == [] and host.dispatched == []
    assert not any(c.startswith(("label", "ready")) for c in host.calls)


def test_c6_kill_switch_turned_on_mid_review_stops_the_next_role(
    cfg: Config, tmp_path: Path
) -> None:
    # gate: off; before QA: off; before the preview label: off; before pushing QA's tests: off;
    # before relaying QA: off; before Reviewer: ON. (Round 1 of #48 added the label and push
    # re-reads.)
    host = FakeHost(tmp_path, paused=[False, False, False, False, False, True], pulls=[pull()])
    run(cfg, host)
    assert roles(host) == ["role qa"]
    assert [d[1] for d in host.dispatched] == ["qa"]


def test_c6_kill_switch_does_not_mark_ready(cfg: Config, tmp_path: Path) -> None:
    pr = pull(qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, paused=[True], pulls=[pr])
    run(cfg, host)
    assert "ready #7" not in host.calls


class PausesWhen(FakeHost):
    """The kill switch turns on once `trigger` appears in the recorded calls: the switch is tied
    to an event, not to how many times the conveyor reads it."""

    trigger: str = ""

    def paused_variable(self) -> bool:
        return any(c.startswith(self.trigger) for c in self.calls)


def paused_when(tmp_path: Path, trigger: str, **kw: object) -> PausesWhen:
    host = PausesWhen(tmp_path, **kw)  # type: ignore[arg-type]
    host.trigger = trigger
    return host


def test_c6_kill_switch_turned_on_during_qa_pushes_and_relays_nothing(
    cfg: Config, tmp_path: Path
) -> None:
    host = paused_when(tmp_path, "role qa", pulls=[pull()], pushed_sha=NEW_SHA)
    run(cfg, host)
    assert roles(host) == ["role qa"]
    assert not any(c.startswith("ff ") for c in host.calls)  # QA's tests not pushed
    assert host.dispatched == []


def test_c6_kill_switch_turned_on_during_the_ready_check_does_not_mark_ready(
    cfg: Config, tmp_path: Path
) -> None:
    pr = pull(draft=True, qa="success", ai_review="success", security_review="success")
    host = paused_when(tmp_path, "ready_check", pulls=[pr])
    run(cfg, host)
    assert "ready_check" in host.calls
    assert "ready #7" not in host.calls


@pytest.mark.parametrize("answer", ["PAUSED", "HOLD", "", "READY?"])
def test_c6_linear_paused_or_held_does_not_mark_ready(
    cfg: Config, tmp_path: Path, answer: str
) -> None:
    """`agents-paused` on the project (or needs-human / not In Review) is read in Linear."""
    pr = pull(draft=True, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr], ready_check=ok(f"Checked.\n{answer}"))
    run(cfg, host)
    assert "ready #7" not in host.calls


def test_c6_ready_check_session_is_read_only(cfg: Config, tmp_path: Path) -> None:
    pr = pull(draft=True, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    check = next(s for s in host.sessions if "about to mark it ready" in s.prompt)
    writes = {"Edit", "Write", "NotebookEdit"}
    assert not writes & {t.split("(")[0] for t in check.tools}
    assert not any("save_" in t or "create_" in t or "delete_" in t for t in check.tools)


def test_c6_kill_switch_stops_relaying_a_lost_verdict_again(cfg: Config, tmp_path: Path) -> None:
    fast = Config(
        state_dir=cfg.state_dir, session_home=cfg.session_home, repo_dir=cfg.repo_dir,
        relay_wait_s=0,
    )  # fmt: skip
    host = FakeHost(tmp_path, pulls=[pull()])
    run(fast, host)  # three verdicts relayed, GitHub shows none of them
    relayed = len(host.dispatched)
    assert relayed == 3
    host.paused = [True]
    run(fast, host)
    assert len(host.dispatched) == relayed


def test_c6_skipped_in_linear_relays_nothing(cfg: Config, tmp_path: Path) -> None:
    """`agents-paused` / needs-human / not In Review is read by the session: SKIPPED."""
    host = FakeHost(tmp_path, pulls=[pull()], roles={"qa": ok("SKIPPED")})
    run(cfg, host)
    assert host.dispatched == []
    assert roles(host) == ["role qa"]
    run(cfg, host)  # the back-off holds on the next pass
    assert roles(host) == ["role qa"]


def test_c6_lock_held_means_no_review(
    cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = FakeHost(tmp_path, pulls=[pull()])
    monkeypatch.setattr(Config, "from_env", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(cli, "LocalHost", lambda _cfg: host)
    with single_run(cfg.state_dir):
        assert cli.main([]) == 0
    assert host.sessions == [] and host.calls == []


def test_c6_daily_review_cap_stops_new_role_sessions(cfg: Config, tmp_path: Path) -> None:
    capped = Config(
        state_dir=cfg.state_dir, session_home=cfg.session_home, repo_dir=cfg.repo_dir,
        daily_review_cap=4,
    )  # fmt: skip
    host = FakeHost(tmp_path, pulls=[pull()])
    run(capped, host)  # 3 sessions
    assert len(roles(host)) == 3
    host.pulls = [pull(sha=NEW_SHA)]
    run(capped, host)  # 3 more would exceed 4
    assert len(roles(host)) == 3
    started = [r for r in RunLog(cfg.state_dir).records() if r["event"] == "session_start"]
    assert len([r for r in started if r.get("stage") in {"qa", "review", "security"}]) <= 4


def test_c6_halt_or_untrusted_checkout_runs_no_review(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], fingerprints=["trusted"])
    run(cfg, host, dry_run=True)  # dry run records nothing
    Conveyor(cfg, host, RunLog(cfg.state_dir), lambda _l: None).trust()
    host.fingerprints = ["changed"]
    run(cfg, host)
    assert host.sessions == [] and host.dispatched == []


def test_c6_dry_run_changes_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()])
    run(cfg, host, dry_run=True)
    assert host.sessions == [] and host.dispatched == []
    assert not any(c.startswith(("label", "ready", "ff ")) for c in host.calls)


def test_c6_at_most_one_pr_reviewed_per_pass(cfg: Config, tmp_path: Path) -> None:
    other = AgentPull(9, "PR_9", "dro-81-ui", "DRO-81", NEW_SHA, True, frozenset(),
                      {"merge-policy": Verdict("pending", "github-actions[bot]",
                                               "Tier high (path x): w")})  # fmt: skip
    host = FakeHost(tmp_path, pulls=[pull(), other])
    run(cfg, host)
    assert {s.prompt.split("#", 1)[1].split()[0] for s in host.sessions} == {"7"}


def test_c6_refused_qa_pushes_use_up_qa_tries_not_the_daily_cap(
    cfg: Config, tmp_path: Path
) -> None:
    """A QA that keeps committing a path it may not push counts as a failed try: after
    `review_attempts` passes QA is left for a human and the other roles go on."""
    refused = HostError("changed a path outside the tests")
    labelled = frozenset({"preview"})
    for _ in range(cfg.review_attempts):
        host = FakeHost(tmp_path, pulls=[pull(labels=labelled)], ff_error=refused)
        run(cfg, host)
        assert roles(host) == ["role qa"]
        assert host.dispatched == []  # nothing relayed for a refused push
    host = FakeHost(tmp_path, pulls=[pull(labels=labelled)], ff_error=refused)
    run(cfg, host)
    assert "role qa" not in roles(host)
    assert roles(host) == ["role reviewer", "role security"]
    assert [e["context"] for e in find(cfg, "review_stuck", pr=7, sha=SHA)] == ["qa"]


def test_c6_ready_check_reads_no_comments(cfg: Config, tmp_path: Path) -> None:
    """Role sessions can write Linear comments, so the check before marking ready reads only
    structured fields of the issue and the project."""
    pr = pull(draft=True, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    run(cfg, host)
    check = next(s for s in host.sessions if "about to mark it ready" in s.prompt)
    assert check.tools, "the check must be able to read Linear"
    assert not any("comment" in t.lower() for t in check.tools)
    assert not any(t.split("(")[0] in {"Bash", "Edit", "Write", "WebFetch"} for t in check.tools)
    assert "ready #7" in host.calls


def test_bot_constant_matches_config(cfg: Config) -> None:
    assert cfg.verdict_creators == (BOT,)
