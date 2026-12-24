"""Local state: the single-run lock and the append-only run log (JSON lines)."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any


class AlreadyRunningError(RuntimeError):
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
            raise AlreadyRunningError(str(state_dir / "conveyor.lock")) from exc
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

    def records(self) -> list[dict[str, Any]]:
        """All records; a torn line becomes {"event": "torn"}."""
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            out.append(rec if isinstance(rec, dict) else {"event": "torn"})
        return out

    def sessions_today(
        self,
        stages: Collection[str] | None = None,
        now: datetime | None = None,
        tz: tzinfo = UTC,
    ) -> int:
        """Sessions started today, optionally only of `stages`. "Today" is the calendar day in
        `tz` (the conveyor uses Europe/Kyiv, Ivan's day). Started, not finished: a crashed run
        still counts. A torn line or a start without a readable time counts against every cap,
        never for it."""
        today = (now or datetime.now(UTC)).astimezone(tz).date()
        count = 0
        for rec in self.records():
            if rec["event"] == "torn":
                count += 1
                continue
            if rec["event"] != "session_start" or (
                stages is not None and rec.get("stage") not in stages
            ):
                continue
            try:
                at = datetime.fromisoformat(str(rec["at"]))
            except (KeyError, ValueError):
                count += 1
                continue
            if (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(tz).date() == today:
                count += 1
        return count

    def last_idle_pick(self) -> datetime | None:
        """When the latest pick (or resume check) found nothing to do: NONE, a SKIPPED claim,
        or a pause on the Linear label."""
        picks = [r for r in self.records() if r["event"] == "pick_answer"]
        if not picks or picks[-1].get("answer") not in {"none", "skipped", "paused"}:
            return None
        try:
            return datetime.fromisoformat(str(picks[-1]["at"]))
        except (KeyError, ValueError):
            return None

    def pending_push(self) -> tuple[str, str] | None:
        """(issue, branch) whose Implementer finished but whose push waited on the kill switch."""
        pending: dict[str, str] = {}
        for rec in self.records():
            issue = str(rec.get("issue", ""))
            if rec["event"] == "push_pending":
                pending[issue] = str(rec.get("branch", ""))
            elif rec["event"] in {"pushed", "push_refused", "needs_human", "needs_human_failed"}:
                pending.pop(issue, None)
        return next(iter(pending.items()), None)

    def pending_claim(self) -> tuple[str, str] | None:
        """(issue, branch) of a claim that never got an Implementer session or a needs-human,
        e.g. because the kill switch was turned on right after the claim. Oldest first."""
        pending: dict[str, str] = {}
        for rec in self.records():
            issue = str(rec.get("issue", ""))
            if rec["event"] == "claimed":
                pending[issue] = str(rec.get("branch", ""))
            elif rec["event"] in {"needs_human", "needs_human_failed"} or (
                rec["event"] == "session_start" and rec.get("stage") == "implement"
            ):
                pending.pop(issue, None)
        return next(iter(pending.items()), None)

    def find(self, event: str, **fields: object) -> list[dict[str, Any]]:
        """Records of `event` whose fields equal `fields`, oldest first."""
        return [
            r
            for r in self.records()
            if r["event"] == event and all(r.get(k) == v for k, v in fields.items())
        ]
