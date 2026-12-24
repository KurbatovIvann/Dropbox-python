"""The upload sweep as the hourly job builds it, on a test's own session."""

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.services.storage import open_storage
from dbx.services.upload_sweep import SweepReport, UploadSweeper


async def sweep_uploads(settings: Settings, session: AsyncSession) -> SweepReport:
    return await UploadSweeper(
        session,
        open_storage(settings),
        min_age=settings.sweep_min_age,
        batch_size=settings.sweep_batch_size,
    ).run()
