"""Local state: the single-run lock and the append-only run log (JSON lines)."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class AlreadyRunning(RuntimeError):
    """Another conveyor process holds the lock."""


@contextmanager
def single_run(state_dir: Path) -> Iterator[None]:
    """Hold an exclusive, non-blocking lock for the whole pass. The OS drops it on exit."""
    state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(state_dir / "conveyor.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunning(str(state_dir / "conveyor.lock")) from exc
        yield
    finally:
        os.close(fd)


class RunLog:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "runs.jsonl"

    def write(self, event: str, **fields: Any) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, sort_keys=True) + "\n")

    def sessions_today(self, now: datetime | None = None) -> int:
        """Sessions started today (UTC). Started, not finished: a crashed run still counts."""
        if not self.path.exists():
            return 0
        today = (now or datetime.now(UTC)).date().isoformat()
        count = 0
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                count += 1  # a torn line counts against the cap, never for it
                continue
            if rec.get("event") == "session_start" and str(rec.get("at", "")).startswith(today):
                count += 1
        return count
