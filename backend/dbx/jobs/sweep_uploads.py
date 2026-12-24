"""`python -m dbx.jobs.sweep_uploads`: one run of the stale-upload sweep (DRO-38), then
of the purge of old trash (DRO-109).

Reads the usual `DBX_*` settings (database, storage, `DBX_SWEEP_MIN_AGE_HOURS`,
`DBX_SWEEP_BATCH_SIZE`) and logs a summary with counts only: no keys, ids or emails.
Exit codes: 0 done, 1 some uploads or trashed files failed (retried next run),
2 configuration error.
"""

import asyncio
import logging
import sys

from pydantic import ValidationError

from dbx.core.config import Settings
from dbx.core.db import new_session
from dbx.core.errors import UnavailableError
from dbx.services.rate_limits import RateLimiter
from dbx.services.storage import open_storage
from dbx.services.trash_purge import PurgeReport, TrashPurger
from dbx.services.upload_sweep import SweepReport, UploadSweeper

EXIT_OK, EXIT_FAILURES, EXIT_CONFIG = 0, 1, 2

log = logging.getLogger("dbx.jobs.sweep_uploads")


async def sweep(settings: Settings) -> tuple[SweepReport, PurgeReport]:
    async with new_session(settings) as session:
        storage = open_storage(settings)
        await RateLimiter(session).forget_old()
        await session.commit()
        sweeper = UploadSweeper(
            session,
            storage,
            min_age=settings.sweep_min_age,
            batch_size=settings.sweep_batch_size,
        )
        return await sweeper.run(), await TrashPurger(session, storage).run()


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:  # name the fields only: values may be secrets
        fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        raise UnavailableError(f"Invalid settings: {fields}") from None


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        report, purge = asyncio.run(sweep(load_settings()))
    except UnavailableError as exc:
        log.error("sweep not run: %s", exc)
        return EXIT_CONFIG
    # One line of words and numbers: scripts/deploy/sweep.sh shows exactly that line.
    log.info(
        "sweep done: scanned=%d counted=%d released=%d skipped=%d failed=%d "
        "expired=%d purged=%d unpurged=%d",
        report.scanned,
        report.counted,
        report.released,
        report.skipped,
        report.failed,
        purge.expired,
        purge.purged,
        purge.unpurged,
    )
    return EXIT_FAILURES if report.failed or purge.unpurged else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
