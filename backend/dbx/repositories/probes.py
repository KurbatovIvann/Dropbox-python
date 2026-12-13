"""Dependency probes used by the readiness check.

Postgres is checked with `SELECT 1` through the SQLAlchemy engine (DRO-22). Storage still
only checks that the endpoint accepts TCP connections until the storage repository lands
(DRO-26: HEAD on the bucket).
"""

import asyncio
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

_DEFAULT_PORTS = {"postgresql": 5432, "postgres": 5432, "http": 80, "https": 443}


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


class TcpProbe:
    """Checks that the host in a URL/DSN accepts a TCP connection within the timeout."""

    def __init__(self, name: str, url: str, timeout_s: float) -> None:
        self.name = name
        self._url = url
        self._timeout_s = timeout_s

    async def check(self) -> ProbeResult:
        if not self._url:
            return ProbeResult(self.name, ok=False, reason="not configured")
        try:
            host, port = _host_port(self._url)
        except ValueError as exc:
            return ProbeResult(self.name, ok=False, reason=str(exc))
        try:
            async with asyncio.timeout(self._timeout_s):
                _, writer = await asyncio.open_connection(host, port)
        except TimeoutError:
            return ProbeResult(self.name, ok=False, reason="timeout")
        except OSError as exc:
            return ProbeResult(self.name, ok=False, reason=type(exc).__name__)
        writer.close()
        await writer.wait_closed()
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


def _host_port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.split("+", 1)[0]
    if not parts.hostname:
        raise ValueError("invalid url")
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    if port is None:
        raise ValueError("unknown port")
    return parts.hostname, port
