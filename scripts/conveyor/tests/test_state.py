"""Lock file and run log."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from conveyor.state import AlreadyRunningError, RunLog, single_run


def test_second_pass_exits_while_one_runs(tmp_path: Path) -> None:
    with single_run(tmp_path), pytest.raises(AlreadyRunningError), single_run(tmp_path):
        pass
    with single_run(tmp_path):  # released after the first pass
        pass


def test_sessions_today_counts_starts_and_torn_lines(tmp_path: Path) -> None:
    log = RunLog(tmp_path)
    assert log.sessions_today() == 0
    log.write("session_start", issue="DRO-1")
    log.write("session_end", issue="DRO-1")
    log.write("claimed", issue="DRO-2")
    with log.path.open("a") as f:
        f.write('{"at": "2020-01-01T00:00:00", "event": "session_start"}\n{torn\n')
    assert log.sessions_today() == 2
    assert log.sessions_today(now=datetime(2020, 1, 1, tzinfo=UTC)) == 2  # old start + torn


def test_stage_filter_and_idle_pick(tmp_path: Path) -> None:
    log = RunLog(tmp_path)
    assert log.last_idle_pick() is None
    log.write("session_start", stage="pick")
    log.write("pick_answer", answer="none")
    log.write("session_start", stage="implement")
    assert log.sessions_today(("pick",)) == 1
    assert log.sessions_today(("claim", "implement", "report")) == 1
    assert log.last_idle_pick() is not None
    log.write("pick_answer", answer="claim", issue="DRO-1")
    assert log.last_idle_pick() is None


def test_pending_claim(tmp_path: Path) -> None:
    log = RunLog(tmp_path)
    assert log.pending_claim() is None
    log.write("claimed", issue="DRO-1", branch="dro-1-a")
    log.write("claimed", issue="DRO-2", branch="dro-2-b")
    assert log.pending_claim() == ("DRO-1", "dro-1-a")
    log.write("session_start", stage="implement", issue="DRO-1")
    log.write("needs_human", issue="DRO-2")
    assert log.pending_claim() is None
