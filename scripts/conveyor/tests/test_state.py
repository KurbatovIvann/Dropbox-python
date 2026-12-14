"""Lock file and run log."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from conveyor.state import AlreadyRunning, RunLog, single_run


def test_second_pass_exits_while_one_runs(tmp_path: Path) -> None:
    with single_run(tmp_path), pytest.raises(AlreadyRunning), single_run(tmp_path):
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
    assert log.sessions_today(datetime(2020, 1, 1, tzinfo=UTC)) == 2  # old start + torn line
