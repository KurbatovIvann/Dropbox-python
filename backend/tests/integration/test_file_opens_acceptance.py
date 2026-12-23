"""DRO-121 acceptance: the hourly limit on downloads, over HTTP and under parallel requests."""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import RateCounter
from dbx.services.rate_limits import FILE_OPENS
from tests.integration.test_trash_acceptance import Person, alice
from tests.integration.test_uploads import bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

COUNTERS = RateCounter.key.startswith(f"{FILE_OPENS.name}:")


async def test_parallel_downloads_cannot_pass_the_limit(
    alice: Person, session: AsyncSession
) -> None:
    file_id = await alice.file()
    path = f"/files/{file_id}/download"
    assert (await alice.call("GET", path)).status_code == 200
    # Nothing that is not handed out counts.
    assert (await alice.call("GET", f"/files/{uuid.uuid4()}/download")).status_code == 404
    counters = select(RateCounter.count).where(COUNTERS)
    assert (await session.scalars(counters)).all() == [1]
    await session.execute(update(RateCounter).where(COUNTERS).values(count=FILE_OPENS.count - 3))
    await session.commit()

    answers = await asyncio.gather(*(alice.call("GET", path) for _ in range(8)))

    assert sorted(a.status_code for a in answers) == [200] * 3 + [429] * 5
    refused = next(a for a in answers if a.status_code == 429)
    assert refused.headers["content-type"] == "application/problem+json"
    assert 0 < int(refused.headers["Retry-After"]) <= 3601
    assert "url" not in refused.json()
    assert (await session.scalars(counters)).all() == [FILE_OPENS.count]
    # Only opening files stops: the rest of the app goes on.
    assert await alice.listed() == {file_id}
