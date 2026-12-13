"""`python -m dbx.jobs.sweep_uploads`: one run of the stale-upload sweep (DRO-38).

Reads the usual `DBX_*` settings (database, storage, `DBX_SWEEP_MIN_AGE_HOURS`,
`DBX_SWEEP_BATCH_SIZE`) and logs a summary with counts only: no keys, ids or emails.
Exit codes: 0 done, 1 some uploads failed (retried next run), 2 configuration error.
"""

import asyncio
import logging
import sys

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.services.upload_sweep import SweepConfigError, SweepReport, build_upload_sweeper

EXIT_OK, EXIT_FAILURES, EXIT_CONFIG = 0, 1, 2

log = logging.getLogger("dbx.jobs.sweep_uploads")


async def sweep(settings: Settings) -> SweepReport:
    engine = get_engine(settings)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            return await build_upload_sweeper(settings, session).run()
    finally:
        await engine.dispose()


def load_settings() -> Settings:
    """Settings with a database URL; raises SweepConfigError otherwise."""
    try:
        settings = Settings()
    except ValidationError as exc:  # name the fields only: values may be secrets
        fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        raise SweepConfigError(f"invalid settings: {fields}") from exc
    if not settings.database_url:
        raise SweepConfigError("the database is not configured")
    return settings


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        report = asyncio.run(sweep(load_settings()))
    except SweepConfigError as exc:
        log.error("sweep not run: %s", exc)
        return EXIT_CONFIG
    log.info(
        "sweep done: scanned=%d counted=%d released=%d skipped=%d failed=%d",
        report.scanned,
        report.counted,
        report.released,
        report.skipped,
        report.failed,
    )
    return EXIT_FAILURES if report.failed else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
