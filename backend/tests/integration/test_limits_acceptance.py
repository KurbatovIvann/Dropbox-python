"""DRO-110 acceptance: the limits over HTTP, as a stranger from the internet meets them."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings, get_settings
from dbx.core.problems import ProblemError
from dbx.repositories.models import User
from dbx.repositories.storage import S3Storage
from dbx.services.rate_limits import ACCOUNTS, ACCOUNTS_PER_IP
from dbx.services.uploads import UNVERIFIED_CAP_BYTES, UploadService
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_uploads import auth, bucket, neon

__all__ = ["bucket", "neon"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

HOME, OFFICE = "198.51.100.23", "2001:db8:7:1::5"


@pytest.fixture
def strangers(app: FastAPI, neon: FakeNeonAuth) -> FakeNeonAuth:
    """Everybody called p0 to p299 may sign in."""
    settings: Settings = app.dependency_overrides[get_settings]()
    emails = ",".join(f"p{n}@example.com" for n in range(300))
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(
        update={"allowed_emails": emails}
    )
    return neon


async def me(client: AsyncClient, neon: FakeNeonAuth, n: int, **headers: str) -> httpx.Response:
    sent = {name.replace("_", "-"): value for name, value in headers.items()}
    return await client.get("/api/v1/me", headers={**auth(neon, f"p{n}"), **sent})


async def test_one_address_gets_20_new_accounts_a_day_whatever_else_it_claims(
    client: AsyncClient, strangers: FakeNeonAuth, session: AsyncSession
) -> None:
    for start in range(0, ACCOUNTS_PER_IP.count, 5):
        answers = await asyncio.gather(
            *(
                me(client, strangers, n, x_vercel_forwarded_for=HOME)
                for n in range(start, start + 5)
            )
        )
        assert [a.status_code for a in answers] == [200] * 5
    assert answers[0].json()["quota_bytes"] == 250 * 1024**2

    refused = await me(
        client,
        strangers,
        50,
        x_vercel_forwarded_for=HOME,
        x_forwarded_for="192.0.2.1",
        x_real_ip="192.0.2.2",
        forwarded="for=192.0.2.3",
    )

    assert refused.status_code == 429
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    left = (midnight + timedelta(days=1) - datetime.now(UTC)).total_seconds()
    assert abs(int(refused.headers["Retry-After"]) - left) < 10
    assert await session.get(User, "sub-p50") is None
    # The people who are in stay in, and the neighbours are not affected.
    assert (await me(client, strangers, 3, x_vercel_forwarded_for=HOME)).status_code == 200
    assert (await me(client, strangers, 51, x_vercel_forwarded_for=OFFICE)).status_code == 200


async def test_200_new_accounts_a_day_and_no_address_in_the_database(
    client: AsyncClient, strangers: FakeNeonAuth, session: AsyncSession
) -> None:
    async def from_own_address(n: int) -> int:
        answer = await me(client, strangers, n, x_vercel_forwarded_for=f"198.51.100.{n % 250}")
        return answer.status_code

    statuses: list[int] = []
    for start in range(0, ACCOUNTS.count + 10, 10):
        statuses += await asyncio.gather(*(from_own_address(n) for n in range(start, start + 10)))

    assert sorted(statuses) == [200] * ACCOUNTS.count + [429] * 10
    assert await session.scalar(select(func.count()).select_from(User)) == ACCOUNTS.count
    for table in ("rate_counters", "rate_salts", "users"):
        rows = (await session.execute(text(f"SELECT * FROM {table}"))).all()  # noqa: S608
        assert "198.51.100" not in repr(rows)


async def test_unverified_accounts_share_2_gb_and_verified_ones_do_not_notice(
    session: AsyncSession, storage_settings: Settings
) -> None:
    free = 1024**2
    session.add_all(
        [
            User(
                id="full",
                email="full@example.com",
                email_verified=False,
                quota_bytes=UNVERIFIED_CAP_BYTES,
                used_bytes=UNVERIFIED_CAP_BYTES - free,
            ),
            User(id="new", email="new@example.com", email_verified=False),
            User(id="checked", email="checked@example.com", email_verified=True),
        ]
    )
    await session.commit()
    uploads = UploadService(session, S3Storage.from_settings(storage_settings))

    with pytest.raises(ProblemError) as refused:
        await uploads.start("new", "a", free + 1, "")
    await session.rollback()
    assert refused.value.status == 409
    assert "Verify your email" in str(refused.value.detail)

    await uploads.start("checked", "a", free + 1, "")
    await uploads.start("new", "a", free, "")
