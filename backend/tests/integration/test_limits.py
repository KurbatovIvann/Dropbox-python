"""Limits against real Postgres: parallel requests at a limit, the hourly cleanup (DRO-110)."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.api.problems import STATUS_OF
from dbx.core.auth import Claims
from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.core.errors import AppError
from dbx.jobs import sweep_uploads
from dbx.repositories.models import RateCounter, RateSalt, User
from dbx.repositories.storage import S3Storage
from dbx.repositories.users import UserRepository
from dbx.services.rate_limits import ACCOUNTS_PER_IP, UPLOAD_STARTS, RateLimiter
from dbx.services.uploads import UploadService
from dbx.services.users import UserService
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

ADDRESS = "203.0.113.7"


async def test_parallel_uploads_cannot_slip_past_the_limit(
    session: AsyncSession, storage_settings: Settings
) -> None:
    await UserRepository(session).create("alice", "alice@example.com")
    # Midday, so the test never runs across the end of a window.
    noon = datetime.now(UTC).replace(hour=12, minute=0)
    for _ in range(UPLOAD_STARTS.count - 3):
        await RateLimiter(session, lambda: noon).use(UPLOAD_STARTS, "alice")
    await session.commit()
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)
    storage = S3Storage.from_settings(storage_settings)

    async def upload() -> int:
        async with factory() as s:
            try:
                await UploadService(s, storage, lambda: noon).start("alice", "a", 1, "")
            except AppError as exc:
                return STATUS_OF[type(exc)]
            return 201

    results = await asyncio.gather(*(upload() for _ in range(8)))

    assert sorted(results) == [201] * 3 + [429] * 5
    user = await UserRepository(session).get_for_update("alice")
    assert user is not None
    assert user.reserved_bytes == 3


async def test_parallel_sign_ups_from_one_address_stop_at_20(session: AsyncSession) -> None:
    factory = async_sessionmaker(get_engine(Settings()), expire_on_commit=False)

    async def sign_up(n: int) -> int:
        async with factory() as s:
            service = UserService(s)
            try:
                # Every account asks twice at once, as the web app does; it counts once.
                await service.current_user(
                    Claims(f"sub-{n // 2}", "a@example.com", email_verified=True), ADDRESS
                )
            except AppError as exc:
                return STATUS_OF[type(exc)]
            return 200

    results = []
    for start in range(0, 2 * (ACCOUNTS_PER_IP.count + 3), 10):  # ten connections at a time
        results += await asyncio.gather(*(sign_up(n) for n in range(start, start + 10)))

    assert set(results) == {200, 429}
    assert await session.scalar(select(func.count()).select_from(User)) == ACCOUNTS_PER_IP.count
    counters = (await session.execute(select(RateCounter.key, RateCounter.count))).all()
    assert sorted(count for _, count in counters) == [ACCOUNTS_PER_IP.count] * 2
    assert ADDRESS not in repr(counters)


async def test_the_hourly_job_forgets_old_counters_and_salts(
    session: AsyncSession, storage_settings: Settings
) -> None:
    now = datetime.now(UTC)
    for days in (0, 1, 4):
        at = now - timedelta(days=days)
        await RateLimiter(session, lambda at=at: at).use_by_ip(ACCOUNTS_PER_IP, ADDRESS)  # type: ignore[misc]
    await session.commit()

    await sweep_uploads.sweep(storage_settings)

    assert await session.scalar(select(func.count()).select_from(RateCounter)) == 2
    days_kept = (await session.scalars(select(RateSalt.day).order_by(RateSalt.day))).all()
    assert list(days_kept) == [(now - timedelta(days=1)).date(), now.date()]


@pytest.mark.usefixtures("migrated")
def test_existing_accounts_keep_their_quota_and_count_as_verified() -> None:
    def run(*statements: str) -> list[tuple[object, ...]]:
        async def go() -> list[tuple[object, ...]]:
            engine = get_engine(Settings())
            async with engine.begin() as conn:
                for statement in statements[:-1]:
                    await conn.execute(text(statement))
                return [tuple(row) for row in await conn.execute(text(statements[-1]))]

        return asyncio.run(go())

    insert = "INSERT INTO users (id, email) VALUES ('{0}', '{0}@example.com')"
    try:
        command.downgrade(alembic_config(), "0005")
        run(insert.format("old"), "SELECT 1")
        command.upgrade(alembic_config(), "head")
        rows = run(
            insert.format("new"), "SELECT id, quota_bytes, email_verified FROM users ORDER BY id"
        )
        assert rows == [("new", 250 * 1024**2, False), ("old", 1024**3, True)]
    finally:
        command.upgrade(alembic_config(), "head")
        run("TRUNCATE nodes, users CASCADE", "SELECT 1")
