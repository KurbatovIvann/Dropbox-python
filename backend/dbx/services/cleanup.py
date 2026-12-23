"""Cleanup that the API starts itself (DRO-122), because GitHub runs the hourly job hours late.

After an ordinary request is answered, one request per `WINDOW` does a small part of what
`dbx.jobs.sweep_uploads` does, with the same code. That code may be stopped at any point and may
run next to itself or to the job: state is checked again under locks, and what is left waits for
the next run. The job stays: it takes large backlogs and works when nobody uses the app.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_engine
from dbx.services.rate_limits import RateLimiter
from dbx.services.trash_purge import build_trash_purger
from dbx.services.upload_sweep import build_upload_sweeper

WINDOW = timedelta(minutes=10)
BATCH = 25  # uploads, released uploads, deleted files and trashed items per run
STEP_TIMEOUT_S = 5.0  # for each step, so that slow uploads do not keep trash from its turn

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


class RequestCleanup:
    def __init__(self, settings: Settings, clock: Callable[[], datetime] = _now) -> None:
        self._settings = settings.model_copy(update={"sweep_batch_size": BATCH})
        self._clock = clock

    async def run(self) -> None:
        """Clean up a little, unless another request has done so in this window. Never raises."""
        if not self._settings.cleanup_on_request:
            return
        if not await self._step("claim", self._claim):
            return
        for name, step in (
            ("uploads", self._sweep_uploads),
            ("trash", self._purge_trash),
            ("counters", self._forget_old),
        ):
            await self._step(name, step)

    async def _step(self, name: str, step: Callable[[AsyncSession], Awaitable[bool]]) -> bool:
        """Run one step in its own session. A failure is logged by its type only: messages of
        database errors carry user ids and object keys."""
        try:
            async with asyncio.timeout(STEP_TIMEOUT_S):
                factory = async_sessionmaker(get_engine(self._settings), expire_on_commit=False)
                async with factory() as session:
                    return await step(session)
        except Exception as exc:
            log.warning("cleanup: %s stopped by %s", name, type(exc).__name__)
            return False

    async def _claim(self, session: AsyncSession) -> bool:
        claimed = await RateLimiter(session, self._clock).first_in("cleanup", WINDOW)
        await session.commit()
        return claimed

    async def _sweep_uploads(self, session: AsyncSession) -> bool:
        report = await build_upload_sweeper(self._settings, session).run()
        if report.failed:
            log.warning("cleanup: %d uploads failed", report.failed)
        return True

    async def _purge_trash(self, session: AsyncSession) -> bool:
        report = await build_trash_purger(self._settings, session, max_files=BATCH).run()
        if report.unpurged:
            log.warning("cleanup: %d trashed files failed", report.unpurged)
        return True

    async def _forget_old(self, session: AsyncSession) -> bool:
        limiter = RateLimiter(session, self._clock)
        await limiter.forget_old()
        # Shows in the database that a run reached its end: the host may stop it earlier.
        await limiter.first_in("cleanup-done", WINDOW)
        await session.commit()
        return True


def get_request_cleanup(
    settings: Annotated[Settings, Depends(get_settings)],
) -> RequestCleanup:
    return RequestCleanup(settings)
