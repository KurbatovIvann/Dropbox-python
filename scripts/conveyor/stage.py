"""What every stage of a pass has in common: its context and logged sessions."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from conveyor.config import Config
from conveyor.host import Host
from conveyor.sessions import Session, SessionResult
from conveyor.state import RunLog


@dataclass
class Stage:
    cfg: Config
    host: Host
    log: RunLog
    out: Callable[[str], None]

    def _session(self, stage: str, session: Session, **fields: object) -> SessionResult:
        self.log.write("session_start", stage=stage, agent=session.agent, **fields)
        started = time.monotonic()
        result = self.host.run_session(session)
        self.log.write(
            "session_end",
            stage=stage,
            outcome=result.outcome,
            detail=result.detail,
            session_id=result.session_id,
            turns=result.turns,
            seconds=round(time.monotonic() - started),
            **fields,
        )
        return result

    def _linear_session(self, agent: str, prompt: str, tools: tuple[str, ...]) -> Session:
        """A short session that only talks to Linear. It runs in the session user's clone: that
        user cannot enter the owner's checkout (DRO-87)."""
        return Session(
            agent=agent,
            prompt=prompt,
            cwd=self.cfg.agent_clone,
            tools=tools,
            max_turns=self.cfg.pick_max_turns,
            timeout_s=self.cfg.pick_timeout_s,
        )
