"""The stale-upload sweep against real Postgres and MinIO (DRO-38)."""

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.core.problems import ProblemError
from dbx.jobs import sweep_uploads
from dbx.repositories.models import Node, User
from dbx.repositories.storage import S3Storage
from dbx.repositories.users import UserRepository
from dbx.services.trash_purge import PurgeReport
from dbx.services.upload_sweep import SweepReport, build_upload_sweeper
from dbx.services.uploads import UploadService, UploadTicket
from tests.integration.test_uploads import Bucket

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

BODY = b"hello, sweep"
USER = "sub-sweep"


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def bucket(storage_settings: Settings) -> Bucket:
    return Bucket(storage_settings)


@pytest.fixture
async def uploads(session: AsyncSession, storage_settings: Settings) -> UploadService:
    await UserRepository(session).get_or_create(USER, "sweep@example.com")
    await session.commit()
    return UploadService(session, S3Storage.from_settings(storage_settings))


async def start(uploads: UploadService, session: AsyncSession, *, age: timedelta) -> UploadTicket:
    """A pending upload that started `age` ago."""
    ticket = await uploads.start(USER, "a.txt", len(BODY), "text/plain")
    await session.execute(
        update(Node).where(Node.id == ticket.file_id).values(created_at=datetime.now(UTC) - age)
    )
    await session.commit()
    return ticket


OLD = timedelta(hours=25)


def key(file_id: uuid.UUID) -> str:
    return f"users/{USER}/{file_id}"


async def sweep(session: AsyncSession, settings: Settings) -> SweepReport:
    return await build_upload_sweeper(settings, session).run()


async def state(session: AsyncSession, file_id: uuid.UUID) -> tuple[Node, User]:
    node, user = await session.get(Node, file_id), await session.get(User, USER)
    assert node is not None
    assert user is not None
    await session.refresh(node)
    await session.refresh(user)
    return node, user


async def test_an_expired_upload_without_an_object_is_released_and_a_recent_one_kept(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    expired = await start(uploads, session, age=OLD)
    recent = await start(uploads, session, age=timedelta(hours=1))

    result = await sweep(session, storage_settings)

    assert result == SweepReport(scanned=1, released=1)
    node, user = await state(session, expired.file_id)
    assert node.released_at is not None
    assert node.deleted_at is not None
    assert (user.used_bytes, user.reserved_bytes) == (0, len(BODY))  # the recent one's bytes
    fresh, _ = await state(session, recent.file_id)
    assert (fresh.deleted_at, fresh.released_at) == (None, None)
    assert not bucket.has(key(expired.file_id))
    assert await sweep(session, storage_settings) == SweepReport()  # idempotent


async def test_an_expired_upload_whose_object_has_the_reserved_size_is_counted(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
    bucket: Bucket,
    http: httpx.AsyncClient,
) -> None:
    ticket = await start(uploads, session, age=OLD)
    put = await http.put(ticket.upload_url, content=BODY, headers=ticket.headers)
    assert put.status_code == 200, put.text

    result = await sweep(session, storage_settings)

    assert result == SweepReport(scanned=1, counted=1)
    node, user = await state(session, ticket.file_id)
    assert (node.status, node.deleted_at, node.released_at) == ("ready", None, None)
    assert (user.used_bytes, user.reserved_bytes) == (len(BODY), 0)
    assert bucket.has(key(ticket.file_id))


async def test_an_expired_upload_with_another_size_is_deleted_and_released(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    ticket = await start(uploads, session, age=OLD)
    bucket.put(key(ticket.file_id), BODY * 2)  # behind the API's back

    result = await sweep(session, storage_settings)

    assert result == SweepReport(scanned=1, released=1)
    assert not bucket.has(key(ticket.file_id))
    node, user = await state(session, ticket.file_id)
    assert node.released_at is not None
    assert (user.used_bytes, user.reserved_bytes) == (0, 0)


async def test_an_upload_expired_by_complete_with_a_late_object_is_deleted_and_released(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    ticket = await start(uploads, session, age=OLD)
    with pytest.raises(ProblemError, match="expired"):
        await uploads.complete(USER, ticket.file_id)
    bucket.put(key(ticket.file_id), BODY)  # the slow PUT finished after complete gave up

    result = await sweep(session, storage_settings)

    assert result == SweepReport(scanned=1, released=1)
    assert not bucket.has(key(ticket.file_id))
    _, user = await state(session, ticket.file_id)
    assert (user.used_bytes, user.reserved_bytes) == (0, 0)


async def test_a_size_mismatch_released_by_complete_is_not_released_twice(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    mismatched = await start(uploads, session, age=OLD)
    bucket.put(key(mismatched.file_id), BODY * 2)
    with pytest.raises(ProblemError, match="size"):
        await uploads.complete(USER, mismatched.file_id)
    await start(uploads, session, age=timedelta(0))  # holds len(BODY) bytes

    result = await sweep(session, storage_settings)

    assert result == SweepReport()
    _, user = await state(session, mismatched.file_id)
    assert (user.used_bytes, user.reserved_bytes) == (0, len(BODY))


async def test_a_cancelled_upload_is_released_after_its_url_and_its_late_object_deleted(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    cancelled = await start(uploads, session, age=timedelta(minutes=30))
    still_signed = await start(uploads, session, age=timedelta(minutes=5))
    await start(uploads, session, age=timedelta(minutes=30))  # slow, but not given up
    for ticket in (cancelled, still_signed):
        await uploads.cancel(USER, ticket.file_id)

    assert await sweep(session, storage_settings) == SweepReport(scanned=1, released=1)
    _, user = await state(session, cancelled.file_id)
    assert (user.used_bytes, user.reserved_bytes) == (0, 2 * len(BODY))

    bucket.put(key(cancelled.file_id), BODY)  # a PUT that began in time ends only now
    assert await sweep(session, storage_settings) == SweepReport()
    assert not bucket.has(key(cancelled.file_id))
    node, _ = await state(session, cancelled.file_id)
    assert node.storage_key is not None

    await session.execute(
        update(Node).where(Node.id == cancelled.file_id).values(created_at=datetime.now(UTC) - OLD)
    )
    await session.commit()
    assert await sweep(session, storage_settings) == SweepReport()
    node, _ = await state(session, cancelled.file_id)
    assert node.storage_key is None


async def test_the_job_runs_one_sweep(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService
) -> None:
    ticket = await start(uploads, session, age=OLD)

    result, purge = await sweep_uploads.sweep(storage_settings)

    assert purge == PurgeReport()
    assert result == SweepReport(scanned=1, released=1)
    node, _ = await state(session, ticket.file_id)
    assert node.released_at is not None
