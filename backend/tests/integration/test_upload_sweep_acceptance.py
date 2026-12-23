"""Acceptance tests for DRO-38 (stale-upload sweep) on real Postgres and MinIO, written by QA.

Each test maps to a "Done when" criterion. The concurrency tests run the actors on separate
database connections at the same time, so row locks are real. Needs DBX_INTEGRATION=1.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dbx.core.config import Settings
from dbx.core.db import get_engine
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeStatus, User
from dbx.repositories.storage import S3Storage
from dbx.repositories.users import UserRepository
from dbx.services.upload_sweep import SweepReport, UploadSweeper, build_upload_sweeper
from dbx.services.uploads import UPLOAD_URL_TTL, UploadService, UploadTicket
from tests.integration.test_uploads import Bucket

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

USER = "sub-sweep-qa"
BODY = b"qa sweep bytes"
LOCK_TIMEOUT_S = 30  # a deadlock between sweep and complete would hang here


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as client:
        yield client


@pytest.fixture
def bucket(storage_settings: Settings) -> Bucket:
    return Bucket(storage_settings)


def own_session() -> AsyncSession:
    """A new session on its own connection (NullPool), for concurrent actors."""
    return async_sessionmaker(get_engine(Settings()), expire_on_commit=False)()


@pytest.fixture
async def uploads(session: AsyncSession, storage_settings: Settings) -> UploadService:
    await UserRepository(session).get_or_create(USER, "sweep-qa@example.com")
    await session.commit()
    return UploadService(session, S3Storage.from_settings(storage_settings))


def min_age(settings: Settings) -> timedelta:
    return timedelta(hours=settings.sweep_min_age_hours)


async def start(
    uploads: UploadService, session: AsyncSession, *, url_expired_ago: timedelta
) -> UploadTicket:
    """A pending upload whose presigned URL expired `url_expired_ago` ago."""
    ticket = await uploads.start(USER, "a.bin", len(BODY), "application/octet-stream")
    created = datetime.now(UTC) - url_expired_ago - UPLOAD_URL_TTL
    await session.execute(update(Node).where(Node.id == ticket.file_id).values(created_at=created))
    await session.commit()
    return ticket


def key(file_id: uuid.UUID) -> str:
    return f"users/{USER}/{file_id}"


async def assert_counters_match_nodes(session: AsyncSession) -> tuple[int, int]:
    """used = sum of ready files; reserved = sum of pending files not yet released."""
    session.expire_all()
    await session.commit()
    user = await session.scalar(select(User).where(User.id == USER))
    nodes = (await session.scalars(select(Node).where(Node.owner_id == USER))).all()
    assert user is not None
    ready = sum(n.size for n in nodes if n.status == NodeStatus.READY)
    held = sum(n.size for n in nodes if n.status == NodeStatus.PENDING and n.released_at is None)
    assert (user.used_bytes, user.reserved_bytes) == (ready, held)
    assert user.reserved_bytes >= 0
    return user.used_bytes, user.reserved_bytes


async def node(session: AsyncSession, file_id: uuid.UUID) -> Node:
    session.expire_all()
    found = await session.scalar(select(Node).where(Node.id == file_id))
    assert found is not None
    await session.commit()
    return found


async def within_timeout[T](call: Awaitable[T]) -> T:
    return await asyncio.wait_for(call, LOCK_TIMEOUT_S)


# ------------------------------------------- criterion 1: URL expired more than N hours ago


async def test_the_sweep_handles_only_uploads_whose_url_expired_more_than_n_hours_ago(
    session: AsyncSession, storage_settings: Settings, uploads: UploadService, bucket: Bucket
) -> None:
    n = min_age(storage_settings)
    assert n >= timedelta(hours=24)  # N >= the longest plausible PUT
    not_yet = await start(uploads, session, url_expired_ago=n - timedelta(minutes=1))
    stale = await start(uploads, session, url_expired_ago=n + timedelta(minutes=5))

    report = await build_upload_sweeper(storage_settings, session).run()

    assert (report.scanned, report.released) == (1, 1)
    assert (await node(session, stale.file_id)).released_at is not None
    kept = await node(session, not_yet.file_id)
    assert (kept.status, kept.deleted_at, kept.released_at) == (NodeStatus.PENDING, None, None)
    assert await assert_counters_match_nodes(session) == (0, len(BODY))


async def test_ready_files_are_never_touched(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
    bucket: Bucket,
    http: httpx.AsyncClient,
) -> None:
    ticket = await uploads.start(USER, "kept.bin", len(BODY), "application/octet-stream")
    put = await http.put(ticket.upload_url, content=BODY, headers=ticket.headers)
    assert put.status_code == 200, put.text
    await uploads.complete(USER, ticket.file_id)
    old = datetime.now(UTC) - timedelta(days=30)
    await session.execute(update(Node).where(Node.id == ticket.file_id).values(created_at=old))
    await session.commit()

    report = await build_upload_sweeper(storage_settings, session).run()

    assert report == SweepReport()
    assert bucket.has(key(ticket.file_id))
    ready = await node(session, ticket.file_id)
    assert (ready.status, ready.deleted_at, ready.released_at) == (NodeStatus.READY, None, None)
    assert await assert_counters_match_nodes(session) == (len(BODY), 0)


# ------------------------ criterion 3: idempotent and safe under concurrency (real locks)


async def test_two_sweeps_at_once_release_each_upload_exactly_once(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
    bucket: Bucket,
) -> None:
    n = min_age(storage_settings) + timedelta(hours=1)
    tickets = [await start(uploads, session, url_expired_ago=n) for _ in range(4)]
    bucket.put(key(tickets[0].file_id), BODY * 2)  # wrong size: deleted, then released
    assert await assert_counters_match_nodes(session) == (0, 4 * len(BODY))

    async def one_sweep() -> SweepReport:
        async with own_session() as s:
            return await build_upload_sweeper(storage_settings, s).run()

    reports = await within_timeout(asyncio.gather(one_sweep(), one_sweep()))

    assert sum(r.released for r in reports) == 4, reports
    assert sum(r.failed for r in reports) == 0, reports
    assert sum(r.counted for r in reports) == 0, reports
    assert await assert_counters_match_nodes(session) == (0, 0)
    assert not any(bucket.has(key(t.file_id)) for t in tickets)


@pytest.mark.parametrize("round_", range(3))
async def test_sweep_and_complete_at_once_count_a_finished_upload_exactly_once(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
    http: httpx.AsyncClient,
    round_: int,
) -> None:
    ticket = await uploads.start(USER, "a.bin", len(BODY), "application/octet-stream")
    put = await http.put(ticket.upload_url, content=BODY, headers=ticket.headers)
    assert put.status_code == 200, put.text
    old = datetime.now(UTC) - min_age(storage_settings) - timedelta(hours=1)
    await session.execute(update(Node).where(Node.id == ticket.file_id).values(created_at=old))
    await session.commit()

    # The race is about an upload that the sweep has already picked, so complete starts then.
    # Before that, complete may win outright and leave the sweep nothing to report.
    picked = asyncio.Event()

    class SignallingStorage(S3Storage):
        async def object_size(self, key: str) -> int | None:
            picked.set()
            return await super().object_size(key)

    async def sweep() -> SweepReport:
        async with own_session() as s:
            storage = SignallingStorage.from_settings(storage_settings)
            return await UploadSweeper(
                s, storage, min_age=min_age(storage_settings), batch_size=10
            ).run()

    async def complete() -> object:
        await picked.wait()
        async with own_session() as s:
            service = UploadService(s, S3Storage.from_settings(storage_settings))
            return await service.complete(USER, ticket.file_id)

    report, completed = await within_timeout(asyncio.gather(sweep(), complete()))

    assert report.failed == 0 and report.released == 0, report
    assert report.counted + report.skipped == 1, report
    assert not isinstance(completed, BaseException)
    final = await node(session, ticket.file_id)
    assert (final.status, final.deleted_at) == (NodeStatus.READY, None)
    assert Bucket(storage_settings).has(key(ticket.file_id))
    assert await assert_counters_match_nodes(session) == (len(BODY), 0)


@pytest.mark.parametrize("round_", range(3))
async def test_sweep_and_complete_at_once_release_an_abandoned_upload_exactly_once(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
    bucket: Bucket,
    round_: int,
) -> None:
    n = min_age(storage_settings) + timedelta(hours=1)
    ticket = await start(uploads, session, url_expired_ago=n)  # never PUT

    async def sweep() -> SweepReport:
        async with own_session() as s:
            return await build_upload_sweeper(storage_settings, s).run()

    async def complete() -> object:
        async with own_session() as s:
            service = UploadService(s, S3Storage.from_settings(storage_settings))
            try:
                return await service.complete(USER, ticket.file_id)
            except ProblemError as exc:
                return exc

    report, completed = await within_timeout(asyncio.gather(sweep(), complete()))

    assert isinstance(completed, ProblemError), completed  # nothing to count
    assert completed.status in (404, 409)
    assert (report.released, report.failed, report.counted) == (1, 0, 0), report
    final = await node(session, ticket.file_id)
    assert final.status == NodeStatus.PENDING
    assert final.deleted_at is not None and final.released_at is not None
    assert not bucket.has(key(ticket.file_id))
    assert await assert_counters_match_nodes(session) == (0, 0)


async def test_the_sweep_takes_the_user_lock_before_the_node_lock(
    session: AsyncSession,
    storage_settings: Settings,
    uploads: UploadService,
) -> None:
    """While another transaction holds the user row, the sweep must not lock the node first:
    a third transaction can still lock the node, so the sweep is not holding it."""
    n = min_age(storage_settings) + timedelta(hours=1)
    ticket = await start(uploads, session, url_expired_ago=n)

    async with own_session() as holder, own_session() as sweep_session:
        await holder.execute(select(User).where(User.id == USER).with_for_update())
        sweeper = UploadSweeper(
            sweep_session,
            S3Storage.from_settings(storage_settings),
            min_age=min_age(storage_settings),
            batch_size=10,
        )
        task = asyncio.create_task(sweeper.run())
        async with own_session() as probe:
            for _ in range(100):  # wait until the sweep is blocked on a row lock
                waiting = await probe.scalar(
                    text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                )
                await probe.rollback()
                if waiting:
                    break
                await asyncio.sleep(0.1)
            assert waiting, "the sweep never waited for the user row"
        assert not task.done()
        async with own_session() as probe:
            await within_timeout(
                probe.execute(
                    select(Node).where(Node.id == ticket.file_id).with_for_update(nowait=True)
                )
            )  # raises if the sweep already locked the node
            await probe.rollback()
        await holder.rollback()
        report = await within_timeout(task)

    assert report.released == 1
    assert await assert_counters_match_nodes(session) == (0, 0)
