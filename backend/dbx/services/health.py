"""Liveness and readiness logic."""

import asyncio
from collections.abc import Sequence
from typing import Annotated

from fastapi import Depends
from sqlalchemy.exc import ArgumentError

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_engine
from dbx.repositories.probes import (
    DependencyProbe,
    NotConfiguredProbe,
    ProbeResult,
    SqlProbe,
    StorageProbe,
)
from dbx.repositories.storage import S3Storage, StorageError


class HealthService:
    """Answers "is the process alive?" and "can it serve traffic?"."""

    def __init__(self, probes: Sequence[DependencyProbe]) -> None:
        self._probes = probes

    def liveness(self) -> dict[str, str]:
        """Liveness never touches external dependencies (Better Stack polls it)."""
        return {"status": "ok"}

    async def readiness(self) -> list[ProbeResult]:
        """Run every probe concurrently and return their results."""
        return list(await asyncio.gather(*(probe.check() for probe in self._probes)))


def get_health_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> HealthService:
    """FastAPI dependency: the service wired with the default probes."""
    postgres: DependencyProbe = NotConfiguredProbe("postgres")
    if settings.database_url:
        try:
            engine = get_engine(settings)
        except ArgumentError:
            # A malformed URL must not turn /healthz (same dependency) into a 500.
            postgres = NotConfiguredProbe("postgres", reason="invalid url")
        else:
            postgres = SqlProbe("postgres", engine, settings.readiness_timeout_s)
    storage: DependencyProbe = NotConfiguredProbe("storage")
    if settings.storage_configured:
        timeout_s = settings.readiness_timeout_s
        try:
            client = S3Storage.from_settings(settings, timeout_s)
        except StorageError as exc:
            storage = NotConfiguredProbe("storage", reason=str(exc))
        else:
            storage = StorageProbe("storage", client, timeout_s)
    return HealthService(probes=[postgres, storage])
