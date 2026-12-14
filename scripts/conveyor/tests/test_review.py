"""The review stage (DRO-75) against a fake host: the per-PR state machine, tier selection, the
preview label, QA's test push, verdict relaying, budgets and the kill switch."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from conveyor.config import PICK_TOOLS, QA_TOOLS, READY_CHECK_TOOLS, REVIEW_READ_TOOLS, Config
from conveyor.conveyor import Conveyor
from conveyor.host import HostError
from conveyor.review import ReviewStage, VerdictError, is_test_path, parse_verdict
from conveyor.state import RunLog

from .fakes import NEW_SHA, SHA, FakeHost, ok, pull, verdict

ALL = ["role qa", "role reviewer", "role security"]


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / "state", session_home=tmp_path / "agent", repo_dir=tmp_path)


def run(cfg: Config, host: FakeHost, dry_run: bool = False) -> list[str]:
    lines: list[str] = []
    code = Conveyor(cfg, host, RunLog(cfg.state_dir), lines.append).run(dry_run)
    return [*lines, f"exit {code}"]


def roles(host: FakeHost) -> list[str]:
    return [c for c in host.calls if c.startswith("role ")]


def events(cfg: Config, name: str) -> list[dict[str, object]]:
    return RunLog(cfg.state_dir).find(name)


# ---------------------------------------------------------------- the state machine


def test_no_verdicts_runs_qa_reviewer_security_in_order(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()])
    out = run(cfg, host)
    assert roles(host) == ALL
    assert out[-1] == "exit 0"
    assert [d[1:3] for d in host.dispatched] == [
        ("qa", "success"),
        ("ai-review", "success"),
        ("security-review", "success"),
    ]
    assert all(d[0] == SHA for d in host.dispatched)
    # Each role starts from its own fresh worktree at HEAD, removed afterwards.
    assert [c for c in host.calls if c.startswith(("pr_worktree", "remove"))] == [
        "pr_worktree qa a",
        "remove qa-dro-80-download",
        "pr_worktree review a",
        "remove review-dro-80-download",
        "pr_worktree security a",
        "remove security-dro-80-download",
    ]
    # The review pass does not go on to pick or claim an issue.
    assert "pick" not in host.calls


def test_role_sessions_are_fresh_scoped_and_credential_free(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()])
    run(cfg, host)
    qa, reviewer, security = host.sessions
    assert (qa.agent, reviewer.agent, security.agent) == ("qa", "reviewer", "security")
    assert qa.tools == QA_TOOLS
    assert reviewer.tools == security.tools == REVIEW_READ_TOOLS
    for s in host.sessions:
        assert s.permission_mode == "dontAsk"
        assert not any("gh" in t.replace("(", " ").split() for t in s.tools)
        assert "no GitHub access" in s.prompt and SHA in s.prompt and "DRO-80" in s.prompt
        assert "SKIPPED" in s.prompt and "**Handoff ·" in s.prompt
        assert s.max_turns == cfg.review_max_turns and s.timeout_s == cfg.review_timeout_s
    assert not any(t.startswith(("Edit", "Write", "Bash(make")) for t in REVIEW_READ_TOOLS)
    assert qa.cwd.name == "qa-dro-80-download" and reviewer.cwd.name == "review-dro-80-download"


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ({"qa": "success"}, ["role reviewer", "role security"]),
        ({"qa": "success", "ai_review": "success"}, ["role security"]),
        ({"qa": "pending", "ai_review": "success", "security_review": "success"}, ["role qa"]),
        ({"qa": "error", "ai_review": "success", "security_review": "success"}, ["role qa"]),
    ],
)
def test_runs_only_the_missing_roles(
    cfg: Config, tmp_path: Path, states: dict[str, str], expected: list[str]
) -> None:
    host = FakeHost(tmp_path, pulls=[pull(states=states)])
    run(cfg, host)
    assert roles(host) == expected


def test_all_success_marks_a_draft_ready(cfg: Config, tmp_path: Path) -> None:
    pr = pull(qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr])
    out = run(cfg, host)
    assert "ready #7" in host.calls and roles(host) == []
    assert any("marked ready" in line for line in out)
    assert events(cfg, "marked_ready")[0]["sha"] == SHA


def test_all_success_on_a_ready_pr_does_nothing(cfg: Config, tmp_path: Path) -> None:
    pr = pull(draft=False, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr], pick=ok("NONE"))
    run(cfg, host)
    assert not any(c.startswith(("ready", "role")) for c in host.calls)
    assert host.calls == ["pick"]  # nothing to review: the pass goes on to the pick


def test_failure_hands_the_pr_to_the_steward_and_waits(cfg: Config, tmp_path: Path) -> None:
    pr = pull(qa="success", ai_review="failure", security_review="success")
    host = FakeHost(tmp_path, pulls=[pr], pick=ok("NONE"))
    run(cfg, host)
    run(cfg, FakeHost(tmp_path, pulls=[pr], pick=ok("NONE")))
    assert roles(host) == [] and "ready #7" not in host.calls
    assert [(e["pr"], e["sha"]) for e in events(cfg, "steward_needed")] == [(7, SHA)]


def test_failure_with_missing_roles_runs_them_first(cfg: Config, tmp_path: Path) -> None:
    """All findings in one round: the Steward waits until every role has a verdict."""
    host = FakeHost(tmp_path, pulls=[pull(qa="failure")])
    run(cfg, host)
    assert roles(host) == ["role reviewer", "role security"]
    assert not events(cfg, "steward_needed")


def test_new_head_after_verdicts_runs_the_roles_again(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, pulls=[pull(qa="failure", ai_review="failure")]))
    moved = FakeHost(tmp_path, pulls=[pull(sha=NEW_SHA)])  # a Steward push or update-branch
    run(cfg, moved)
    assert roles(moved) == ALL
    assert all(d[0] == NEW_SHA for d in moved.dispatched)


def test_every_role_runs_even_after_a_failure(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], roles={"qa": verdict("failure")})
    run(cfg, host)
    assert roles(host) == ALL
    assert [d[2] for d in host.dispatched] == ["failure", "success", "success"]


def test_relayed_verdict_not_yet_visible_is_not_rerun(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, pulls=[pull()]))
    again = FakeHost(tmp_path, pulls=[pull()], pick=ok("NONE"))  # statuses not posted yet
    run(cfg, again)
    assert roles(again) == [] and again.dispatched == []


def test_stale_relayed_verdict_is_relayed_again_without_a_session(
    cfg: Config, tmp_path: Path
) -> None:
    run(cfg, FakeHost(tmp_path, pulls=[pull()]))
    later = FakeHost(tmp_path, pulls=[pull()], pick=ok("NONE"))
    stale = Config(**{**cfg.__dict__, "relay_wait_s": 0})
    run(stale, later)
    assert roles(later) == []
    assert [d[1] for d in later.dispatched] == ["qa", "ai-review", "security-review"]


def test_a_role_without_verdict_is_retried_then_left_for_a_human(
    cfg: Config, tmp_path: Path
) -> None:
    bad = {"reviewer": ok("no verdict here")}
    first = FakeHost(tmp_path, pulls=[pull(qa="success")], roles=bad)
    assert run(cfg, first)[-1] == "exit 1"
    assert roles(first) == ["role reviewer"] and first.dispatched == []
    second = FakeHost(tmp_path, pulls=[pull(qa="success")], roles=bad)
    run(cfg, second)
    assert roles(second) == ["role reviewer"]
    third = FakeHost(tmp_path, pulls=[pull(qa="success")], roles=bad)
    out = run(cfg, third)
    # Reviewer gave up after two tries; Security still runs.
    assert roles(third) == ["role security"]
    assert any("gave no verdict 2 times" in line for line in out)
    assert len(events(cfg, "review_stuck")) == 1


def test_skipped_in_linear_backs_off(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], roles={"qa": ok("Not In Review.\nSKIPPED")})
    assert run(cfg, host)[-1] == "exit 0"
    assert roles(host) == ["role qa"] and host.dispatched == []
    later = FakeHost(tmp_path, pulls=[pull()], pick=ok("NONE"))
    run(cfg, later)
    assert roles(later) == []


def test_one_pr_per_pass_oldest_first(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(number=5), pull(number=9, sha=NEW_SHA)])
    run(cfg, host)
    assert {d[0] for d in host.dispatched} == {SHA}


def test_ready_prs_do_not_stop_the_review_of_others(cfg: Config, tmp_path: Path) -> None:
    done = pull(number=3, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[done, pull(number=9, sha=NEW_SHA)])
    run(cfg, host)
    assert "ready #3" in host.calls and roles(host) == ALL


# ---------------------------------------------------------------- tier selection


@pytest.mark.parametrize("tier", ["low", "medium", "high", "critical", None])
def test_security_runs_on_every_tier(cfg: Config, tmp_path: Path, tier: str | None) -> None:
    """A forged github-actions[bot] merge-policy status could claim any tier (review of #48,
    round 2), so the tier never decides whether Security runs."""
    host = FakeHost(tmp_path, pulls=[pull(tier=tier, labels=frozenset({"risk:low"}))])
    run(cfg, host)
    assert roles(host) == ALL


def test_no_pr_is_ready_without_security(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(tier="low", qa="success", ai_review="success")])
    run(cfg, host)
    assert "ready #7" not in host.calls and roles(host) == ["role security"]


# ---------------------------------------------------------------- preview and QA's push


def test_draft_gets_the_preview_label_and_qa_gets_the_url(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()])
    run(cfg, host)
    assert host.calls.index("label #7 preview") < host.calls.index("wait_preview")
    assert host.calls.index("wait_preview") < host.calls.index("role qa")
    qa = host.sessions[0]
    assert "E2E_BASE_URL=https://dropbox-python-git-dro-80-x.vercel.app" in qa.prompt
    assert qa.allowed_domains == ("dropbox-python-git-dro-80-x.vercel.app",)
    assert all(s.allowed_domains == () for s in host.sessions[1:])


def test_labelled_or_ready_pr_gets_no_new_label(cfg: Config, tmp_path: Path) -> None:
    for pr in (pull(labels=frozenset({"preview"})), pull(draft=False)):
        host = FakeHost(tmp_path, pulls=[pr])
        run(Config(**{**cfg.__dict__, "state_dir": tmp_path / str(pr.draft)}), host)
        assert not any(c.startswith("label") for c in host.calls)


def test_qa_without_a_preview_runs_e2e_locally(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], preview=None)
    run(cfg, host)
    assert "No preview is available" in host.sessions[0].prompt
    assert host.sessions[0].allowed_domains == ()


def test_qa_tests_are_pushed_and_later_verdicts_go_on_the_new_head(
    cfg: Config, tmp_path: Path
) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], pushed_sha=NEW_SHA)
    run(cfg, host)
    assert "ff conveyor/qa/dro-80-download -> dro-80-download on a" in host.calls
    assert [(d[0], d[1]) for d in host.dispatched] == [
        (NEW_SHA, "qa"),
        (NEW_SHA, "ai-review"),
        (NEW_SHA, "security-review"),
    ]
    assert "pr_worktree review b" in host.calls  # the Reviewer sees QA's tests
    allowed = host.allowed_paths[0]
    assert allowed("backend/tests/test_files.py") and allowed("web/e2e/download.spec.ts")
    assert not allowed("backend/dbx/api/files.py")


def test_refused_qa_pushes_count_as_failed_tries(cfg: Config, tmp_path: Path) -> None:
    """A QA that keeps committing a refused path must not rerun every pass and use up the day's
    review cap (review of #48, round 2)."""
    refused = HostError("changed a path")
    for _ in range(cfg.review_attempts):
        host = FakeHost(tmp_path, pulls=[pull(labels=LABELLED)], ff_error=refused)
        run(cfg, host)
        assert roles(host) == ["role qa"]
    host = FakeHost(tmp_path, pulls=[pull(labels=LABELLED)], ff_error=refused)
    run(cfg, host)
    assert roles(host) == ["role reviewer", "role security"]  # QA is left for a human
    assert [e["context"] for e in events(cfg, "review_stuck")] == ["qa"]


def test_refused_qa_push_relays_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], ff_error=HostError("changed a path"))
    assert run(cfg, host)[-1] == "exit 1"
    assert roles(host) == ["role qa"] and host.dispatched == []
    assert events(cfg, "tests_push_refused")


def test_read_only_roles_never_push(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(qa="success")])
    run(cfg, host)
    assert not any(c.startswith("ff ") for c in host.calls)


@pytest.mark.parametrize(
    ("path", "ok_"),
    [
        ("backend/tests/test_download.py", True),
        ("backend/tests/integration/conftest.py", False),
        ("backend/tests/pytest.ini", False),
        ("scripts/conveyor/tests/pyproject.toml", False),
        ("web/e2e/playwright.config.ts", False),
        ("backend/tests/fixtures/files.json", True),
        ("web/e2e/files.spec.ts", True),
        ("web/src/features/files/FileList.test.tsx", True),
        ("scripts/conveyor/tests/test_review.py", True),
        ("backend/dbx/api/files.py", False),
        ("web/src/features/files/FileList.tsx", False),
        (".github/workflows/ci.yml", False),
        ("Makefile", False),
        ("backend/tests/../dbx/main.py", False),
        ("backend/tests", False),
    ],
)
def test_is_test_path(path: str, ok_: bool) -> None:
    assert is_test_path(path) is ok_


# ---------------------------------------------------------------- verdict parsing


def test_parse_verdict() -> None:
    assert parse_verdict('x\n{"verdict": "success", "summary": "3/3 criteria"}') == (
        "success",
        "3/3 criteria",
    )
    assert parse_verdict("Not In Review.\nSKIPPED") is None
    long = parse_verdict('{"verdict": "failure", "summary": "' + "a\\n" * 200 + '"}')
    assert long is not None and len(long[1]) <= 120 and "\n" not in long[1]
    for bad in ("", "LGTM", '{"verdict": "approve", "summary": "x"}', '{"verdict": "success"}'):
        with pytest.raises(VerdictError):
            parse_verdict(bad)


# ---------------------------------------------------------------- rails


LABELLED = frozenset({"preview"})


def test_kill_switch_before_each_role(cfg: Config, tmp_path: Path) -> None:
    # Reads: gate, before QA, before QA's push, before relaying qa, before the Reviewer.
    host = FakeHost(tmp_path, pulls=[pull(labels=LABELLED)], paused=[False] * 4 + [True])
    assert run(cfg, host)[-1] == "exit 0"
    assert roles(host) == ["role qa"]
    assert [d[1] for d in host.dispatched] == ["qa"]


def test_kill_switch_before_relaying(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull(labels=LABELLED)], paused=[False] * 3 + [True])
    run(cfg, host)
    assert roles(host) == ["role qa"] and host.dispatched == []


def test_kill_switch_during_qa_stops_its_push(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(
        tmp_path, pulls=[pull(labels=LABELLED)], paused=[False, False, True], pushed_sha=NEW_SHA
    )
    assert run(cfg, host)[-1] == "exit 0"
    assert roles(host) == ["role qa"]
    assert not any(c.startswith("ff ") for c in host.calls) and host.dispatched == []
    # Not a failed try: QA runs again on the next unpaused pass.
    again = FakeHost(tmp_path, pulls=[pull(labels=LABELLED)])
    run(cfg, again)
    assert roles(again) == ALL


def test_kill_switch_before_the_preview_label(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], paused=[False, False, True])
    run(cfg, host)
    assert roles(host) == [] and not any(c.startswith("label") for c in host.calls)


def test_kill_switch_before_relaying_again(cfg: Config, tmp_path: Path) -> None:
    run(cfg, FakeHost(tmp_path, pulls=[pull()]))
    stale = Config(**{**cfg.__dict__, "relay_wait_s": 0})
    later = FakeHost(tmp_path, pulls=[pull()], pick=ok("NONE"), paused=[False, True])
    run(stale, later)
    assert later.dispatched == []


def test_kill_switch_before_marking_ready(cfg: Config, tmp_path: Path) -> None:
    done = pull(qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[done], pick=ok("NONE"), paused=[False, True])
    run(cfg, host)
    assert "ready #7" not in host.calls and "ready_check" not in host.calls
    # The variable turns on while the Linear check runs: still not marked.
    host = FakeHost(tmp_path, pulls=[done], pick=ok("NONE"), paused=[False, False, True])
    run(cfg, host)
    assert "ready_check" in host.calls and "ready #7" not in host.calls


@pytest.mark.parametrize("answer", ["HOLD", "PAUSED", "something else"])
def test_linear_must_allow_marking_ready(cfg: Config, tmp_path: Path, answer: str) -> None:
    done = pull(qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[done], pick=ok("NONE"), ready_check=ok(answer))
    run(cfg, host)
    assert "ready_check" in host.calls and "ready #7" not in host.calls
    check = next(s for s in host.sessions if "about to mark it ready" in s.prompt)
    assert check.tools == READY_CHECK_TOOLS  # fields only: no comments, no writes
    assert set(READY_CHECK_TOOLS) <= set(PICK_TOOLS)
    # A hold backs off: no new check session on the next pass.
    again = FakeHost(tmp_path, pulls=[done], pick=ok("NONE"))
    run(cfg, again)
    assert "ready_check" not in again.calls


def test_skipped_sessions_never_make_a_role_stuck(cfg: Config, tmp_path: Path) -> None:
    """A long pause answers SKIPPED again and again; that is no failed try (review of #48)."""
    skipped = {"reviewer": ok("SKIPPED")}
    backoff = Config(**{**cfg.__dict__, "idle_backoff_s": 0})
    for _ in range(4):
        run(backoff, FakeHost(tmp_path, pulls=[pull(qa="success")], roles=skipped))
    host = FakeHost(tmp_path, pulls=[pull(qa="success")])
    run(backoff, host)
    assert roles(host) == ["role reviewer", "role security"]
    assert not events(cfg, "review_stuck")


def test_paused_pass_reviews_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], paused=[True])
    run(cfg, host)
    assert host.calls == []


def test_daily_review_cap(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(cfg.daily_review_cap - 2):
        log.write("session_start", stage="review")
    host = FakeHost(tmp_path, pulls=[pull()], pick=ok("NONE"))
    out = run(cfg, host)
    assert roles(host) == [] and any("review session cap" in line for line in out)
    # Two fit when only two roles are missing.
    host = FakeHost(tmp_path, pulls=[pull(qa="success")])
    run(cfg, host)
    assert roles(host) == ["role reviewer", "role security"]


def test_review_cap_is_separate_from_the_work_cap(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    for _ in range(cfg.daily_session_cap):
        log.write("session_start", stage="implement")
    host = FakeHost(tmp_path, pulls=[pull()])
    run(cfg, host)
    assert roles(host) == ALL


def test_changed_fingerprint_relays_nothing(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls=[pull()], fingerprints=["same", "same", "planted"])
    assert run(cfg, host)[-1] == "exit 1"
    assert roles(host) == ["role qa"] and host.dispatched == []
    assert events(cfg, "review_refused")


def test_unreadable_pulls_fall_through_to_the_pick(cfg: Config, tmp_path: Path) -> None:
    host = FakeHost(tmp_path, pulls_error=HostError("gh failed"), pick=ok("NONE"))
    out = run(cfg, host)
    assert host.calls == ["pick"] and any("review skipped" in line for line in out)


def test_dry_run_reviews_and_writes_nothing(cfg: Config, tmp_path: Path) -> None:
    done = pull(number=3, qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[done, pull(number=9, sha=NEW_SHA)])
    out = run(cfg, host, dry_run=True)
    assert host.calls == [] and host.sessions == []
    assert "would mark PR #3 (DRO-80) ready for review" in out
    assert any(line.startswith("would review PR #9") for line in out)
    assert not RunLog(cfg.state_dir).path.exists()


def test_relay_failure_is_logged_and_retried_with_a_session(cfg: Config, tmp_path: Path) -> None:
    class Failing(FakeHost):
        def dispatch_status(self, sha: str, context: str, state: str, description: str) -> None:
            raise HostError("dispatch failed")

    host = Failing(tmp_path, pulls=[pull(tier="medium", qa="success")])
    run(cfg, host)
    assert events(cfg, "relay_failed") and not events(cfg, "verdict")


def test_stage_is_usable_on_its_own(cfg: Config, tmp_path: Path) -> None:
    """The Steward stage (DRO-77) builds on the same pieces; plan() is pure apart from logs."""
    stage = ReviewStage(
        cfg, FakeHost(tmp_path), RunLog(cfg.state_dir), print, lambda *a, **k: ok("")
    )
    assert stage.plan(pull()) == ("run", ["qa", "ai-review", "security-review"])
    assert stage.plan(pull(qa="failure", ai_review="success", security_review="success")) == (
        "steward",
        ["qa"],
    )


def test_old_relayed_verdict_timestamps(cfg: Config, tmp_path: Path) -> None:
    log = RunLog(cfg.state_dir)
    log.write("verdict", pr=7, sha=SHA, context="qa", state="success", summary="ok")
    stage = ReviewStage(cfg, FakeHost(tmp_path), log, print, lambda *a, **k: ok(""))
    assert stage.plan(pull())[0] == "run"  # Reviewer and Security still to run
    assert stage.plan(pull())[1] == ["ai-review", "security-review"]
    record = log.find("verdict")[0]
    old = {**record, "at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()}
    assert stage._older(old, cfg.relay_wait_s)


def test_moved_head_is_not_marked_ready(cfg: Config, tmp_path: Path) -> None:
    """The verdicts belong to the listed HEAD; a push since then has none (Security A2)."""
    done = pull(qa="success", ai_review="success", security_review="success")
    host = FakeHost(tmp_path, pulls=[done], pick=ok("NONE"), heads={7: NEW_SHA})
    out = run(cfg, host)
    assert "ready #7" not in host.calls
    assert any("HEAD moved" in line for line in out)
    assert events(cfg, "ready_skipped")
