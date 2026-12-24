"""Cleanup that the API starts itself (DRO-122), because GitHub runs the hourly job hours late.

After an ordinary request is answered, one request per `WINDOW` does a small part of what
`dbx.jobs.sweep_uploads` does, with the same code. That code may be stopped at any point and may
run next to itself or to the job: state is checked again under locks, and what is left waits for
the next run. The job stays: it takes large backlogs and works when nobody uses the app.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.clock import Clock, utc_now
from dbx.core.config import Settings
from dbx.core.db import new_session
from dbx.services.rate_limits import RateLimiter
from dbx.services.storage import open_storage
from dbx.services.trash_purge import TrashPurger
from dbx.services.upload_sweep import UploadSweeper

WINDOW = timedelta(minutes=10)
BATCH = 25  # uploads, released uploads, deleted files and trashed items per run
STEP_TIMEOUT_S = 5.0  # for each step, so that slow uploads do not keep trash from its turn

log = logging.getLogger(__name__)


class RequestCleanup:
    def __init__(self, settings: Settings, clock: Clock = utc_now) -> None:
        self._settings = settings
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
                async with new_session(self._settings) as session:
                    return await step(session)
        except Exception as exc:  # noqa: BLE001 - the user has their answer; the next run retries
            log.warning("cleanup: %s stopped by %s", name, type(exc).__name__)
            return False

    async def _claim(self, session: AsyncSession) -> bool:
        claimed = await RateLimiter(session, self._clock).first_in("cleanup", WINDOW)
        await session.commit()
        return claimed

    async def _sweep_uploads(self, session: AsyncSession) -> bool:
        sweeper = UploadSweeper(
            session,
            open_storage(self._settings),
            min_age=self._settings.sweep_min_age,
            batch_size=BATCH,
        )
        report = await sweeper.run()
        if report.failed:
            log.warning("cleanup: %d uploads failed", report.failed)
        return True

    async def _purge_trash(self, session: AsyncSession) -> bool:
        report = await TrashPurger(session, open_storage(self._settings)).run(max_files=BATCH)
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
