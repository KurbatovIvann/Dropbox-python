"""DRO-122: the cleanup that an ordinary request starts, against Postgres and MinIO."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.repositories.models import Node, RateCounter, User
from dbx.repositories.storage import S3Storage, StorageError
from dbx.services import cleanup
from dbx.services.cleanup import WINDOW, RequestCleanup
from dbx.services.upload_sweep import build_upload_sweeper
from tests.integration.test_trash_acceptance import SIZE, Person, alice
from tests.integration.test_uploads import Bucket, bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


async def make_old(session: AsyncSession, by: timedelta) -> None:
    await session.execute(
        update(Node).values(created_at=Node.created_at - by, trashed_at=Node.trashed_at - by)
    )
    await session.commit()


async def runs(session: AsyncSession) -> dict[str, int]:
    """How often a run was tried and how often one reached its end, over all windows."""
    rows = await session.execute(
        select(RateCounter.key, RateCounter.count).where(RateCounter.key.like("cleanup%"))
    )
    result: dict[str, int] = {}
    for key, count in rows:
        result[key] = result.get(key, 0) + count
    await session.commit()
    return result


async def counters(session: AsyncSession) -> tuple[int, int]:
    row = (await session.execute(select(User.used_bytes, User.reserved_bytes))).one()
    await session.commit()
    return row[0], row[1]


async def test_a_visit_releases_a_cancelled_upload_and_deletes_old_trash(
    alice: Person, bucket: Bucket, session: AsyncSession
) -> None:
    kept, trashed, cancelled = await alice.file(), await alice.file(), await alice.start()
    assert (await alice.call("POST", f"/nodes/{trashed}/trash")).status_code == 204
    assert (await alice.call("DELETE", f"/uploads/{cancelled}")).status_code == 204
    await make_old(session, timedelta(days=31))
    assert await counters(session) == (2 * SIZE, SIZE)

    response = await alice.call("GET", "/me")

    assert response.status_code == 200
    assert response.json()["reserved_bytes"] == SIZE  # answered before the cleanup
    assert await counters(session) == (SIZE, 0)
    assert await alice.trash() == []
    assert [bucket.has(f"users/sub-alice/{i}") for i in (kept, trashed, cancelled)] == [
        True,
        False,
        False,
    ]
    assert await runs(session) == {"cleanup": 1, "cleanup-done": 1}


async def test_one_of_many_requests_cleans_up_and_the_next_window_gets_a_turn(
    alice: Person, session: AsyncSession, storage_settings: Settings
) -> None:
    at = datetime(2026, 12, 23, 10, 9, 59, tzinfo=UTC)

    await asyncio.gather(*(RequestCleanup(storage_settings, lambda: at).run() for _ in range(8)))
    assert await runs(session) == {"cleanup": 8, "cleanup-done": 1}

    await RequestCleanup(storage_settings, lambda: at + WINDOW).run()
    assert (await runs(session))["cleanup-done"] == 2


async def test_the_setting_turns_it_off(
    alice: Person, session: AsyncSession, storage_settings: Settings
) -> None:
    off = storage_settings.model_copy(update={"cleanup_on_request": False})

    await RequestCleanup(off).run()

    assert await runs(session) == {}


@pytest.mark.parametrize("call", range(3))
async def test_a_run_cut_off_at_any_storage_call_leaves_the_counts_right(
    call: int,
    alice: Person,
    session: AsyncSession,
    storage_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HEAD, DELETE, HEAD: the run stops at one of them, as when the host freezes it."""
    cancelled = await alice.start()
    await alice.call("DELETE", f"/uploads/{cancelled}")
    await make_old(session, timedelta(minutes=30))
    seen = 0

    def cut_off(real: Callable[[S3Storage, str], Awaitable[object]]) -> object:
        async def method(self: S3Storage, key: str) -> object:
            nonlocal seen
            seen += 1
            if seen == call + 1:
                await asyncio.sleep(60)
            return await real(self, key)

        return method

    monkeypatch.setattr(cleanup, "STEP_TIMEOUT_S", 0.5)
    with monkeypatch.context() as patch:
        patch.setattr(S3Storage, "object_size", cut_off(S3Storage.object_size))
        patch.setattr(S3Storage, "delete", cut_off(S3Storage.delete))
        assert (await alice.call("GET", "/me")).status_code == 200
    assert seen == call + 1
    assert await counters(session) == (0, SIZE)  # not confirmed gone, so still reserved

    later = datetime.now(UTC) + WINDOW
    monkeypatch.setattr(cleanup, "STEP_TIMEOUT_S", 5.0)
    await RequestCleanup(storage_settings, lambda: later).run()

    assert await counters(session) == (0, 0)
    storage = S3Storage.from_settings(storage_settings)
    assert await storage.object_size(f"users/sub-alice/{cancelled}") is None


async def test_storage_down_does_not_reach_the_user_or_the_log(
    alice: Person,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cancelled = await alice.start()
    await alice.call("DELETE", f"/uploads/{cancelled}")
    await make_old(session, timedelta(minutes=30))

    async def down(self: S3Storage, key: str) -> int:
        raise StorageError(f"no answer for {key}")

    monkeypatch.setattr(S3Storage, "object_size", down)

    assert (await alice.call("GET", "/me")).status_code == 200

    assert await counters(session) == (0, SIZE)
    assert "cleanup: 1 uploads failed" in caplog.text
    assert cancelled not in caplog.text and "alice" not in caplog.text


async def test_the_job_at_the_same_time_releases_once(
    alice: Person, session: AsyncSession, storage_settings: Settings
) -> None:
    for _ in range(5):
        await alice.call("DELETE", f"/uploads/{await alice.start()}")
    await alice.start()  # still running: its bytes stay reserved
    await session.execute(
        update(Node)
        .where(Node.deleted_at.is_not(None))
        .values(created_at=Node.created_at - timedelta(minutes=30))
    )
    await session.commit()

    await asyncio.gather(
        RequestCleanup(storage_settings).run(),
        build_upload_sweeper(storage_settings, session).run(),
    )

    assert await counters(session) == (0, SIZE)
