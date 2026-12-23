"""The cleanup after a request never raises (DRO-122); the rest is in integration/test_cleanup."""

import pytest

from dbx.core.config import Settings
from dbx.services.cleanup import RequestCleanup


@pytest.mark.parametrize("url", ["", "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"])
async def test_without_a_database_it_only_logs_the_type(
    url: str, caplog: pytest.LogCaptureFixture
) -> None:
    await RequestCleanup(Settings(_env_file=None, database_url=url)).run()

    assert "cleanup: claim stopped by " in caplog.text
    assert "127.0.0.1" not in caplog.text


async def test_turned_off_it_does_not_try(caplog: pytest.LogCaptureFixture) -> None:
    await RequestCleanup(Settings(_env_file=None, cleanup_on_request=False)).run()

    assert caplog.text == ""
