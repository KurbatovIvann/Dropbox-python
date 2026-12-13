"""Dependency probes used by the readiness check.

Postgres is checked with `SELECT 1` through the SQLAlchemy engine (DRO-22), storage with a
HEAD on the bucket (DRO-26).
"""

import asyncio
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from dbx.repositories.storage import ObjectStorage, StorageError


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of one dependency probe."""

    name: str
    ok: bool
    reason: str | None = None


class DependencyProbe(Protocol):
    """Anything the readiness check can ask "are you reachable?"."""

    name: str

    async def check(self) -> ProbeResult: ...


class StorageProbe:
    """HEADs the bucket within the timeout (reachable, keys valid, bucket exists)."""

    def __init__(self, name: str, storage: ObjectStorage, timeout_s: float) -> None:
        self.name = name
        self._storage = storage
        self._timeout_s = timeout_s

    async def check(self) -> ProbeResult:
        try:
            async with asyncio.timeout(self._timeout_s):
                await self._storage.check_bucket()
        except TimeoutError:
            return ProbeResult(self.name, ok=False, reason="timeout")
        except StorageError as exc:
            # The error code or type only: messages can carry hostnames or bucket names.
            return ProbeResult(self.name, ok=False, reason=str(exc))
        return ProbeResult(self.name, ok=True)


class NotConfiguredProbe:
    """A dependency without configuration: always reports "not configured"."""

    def __init__(self, name: str, reason: str = "not configured") -> None:
        self.name = name
        self._reason = reason

    async def check(self) -> ProbeResult:
        return ProbeResult(self.name, ok=False, reason=self._reason)


class SqlProbe:
    """Runs `SELECT 1` through the engine within the timeout."""

    def __init__(self, name: str, engine: AsyncEngine, timeout_s: float) -> None:
        self.name = name
        self._engine = engine
        self._timeout_s = timeout_s

    async def check(self) -> ProbeResult:
        try:
            async with asyncio.timeout(self._timeout_s), self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except TimeoutError:
            return ProbeResult(self.name, ok=False, reason="timeout")
        # TypeError: asyncpg rejects an unknown connect option from the URL query.
        except (OSError, SQLAlchemyError, TypeError) as exc:
            # Only the type: messages can carry hostnames or user names.
            return ProbeResult(self.name, ok=False, reason=type(exc).__name__)
        return ProbeResult(self.name, ok=True)
