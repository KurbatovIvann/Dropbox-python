"""DRO-109 and DRO-120 acceptance: what the hourly job deletes, and above all what it does not."""

import os
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.repositories.models import Node, User
from dbx.services.trash_purge import PurgeReport, build_trash_purger
from dbx.services.upload_sweep import SweepReport, build_upload_sweeper
from tests.integration.test_trash_acceptance import SIZE, Person, alice, bob
from tests.integration.test_uploads import BODY, Bucket, bucket, neon, storage_http

__all__ = ["alice", "bob", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


async def run_job(session: AsyncSession, settings: Settings) -> tuple[SweepReport, PurgeReport]:
    """The two steps of `dbx.jobs.sweep_uploads`, in its order."""
    swept = await build_upload_sweeper(settings, session).run()
    return swept, await build_trash_purger(settings, session).run()


async def used(session: AsyncSession) -> dict[str, tuple[int, int]]:
    rows = await session.execute(select(User.id, User.used_bytes, User.reserved_bytes))
    return {user_id: (used_bytes, reserved) for user_id, used_bytes, reserved in rows}


async def test_only_old_trash_goes_for_everyone(
    alice: Person,
    bob: Person,
    bucket: Bucket,
    session: AsyncSession,
    storage_settings: Settings,
) -> None:
    folder = await alice.folder("Old")
    inside, kept = await alice.file(folder), await alice.file()
    recent, bobs_old = await alice.file(), await bob.file()
    for person, item in ((alice, folder), (bob, bobs_old)):
        assert (await person.call("POST", f"/nodes/{item}/trash")).status_code < 300
    # Everything is old by its upload; only the first two are old by the time in trash.
    await session.execute(update(Node).values(created_at=Node.created_at - timedelta(days=90)))
    await session.execute(
        update(Node)
        .where(Node.trashed_at.is_not(None))
        .values(trashed_at=Node.trashed_at - timedelta(days=30, minutes=1))
    )
    await session.commit()
    assert (await alice.call("POST", f"/nodes/{recent}/trash")).status_code < 300

    swept, purge = await run_job(session, storage_settings)

    assert (purge.expired, purge.purged, purge.unpurged, swept.failed) == (2, 2, 0, 0)
    assert await alice.trash() == [recent]
    assert await bob.trash() == []
    assert await alice.listed() == {kept}
    assert [bucket.has(f"users/sub-alice/{i}") for i in (inside, kept, recent)] == [
        False,
        True,
        True,
    ]
    assert not bucket.has(f"users/sub-bob/{bobs_old}")
    assert await used(session) == {"sub-alice": (2 * SIZE, 0), "sub-bob": (0, 0)}

    again = await run_job(session, storage_settings)
    assert again[1] == PurgeReport()
    assert bucket.has(f"users/sub-alice/{kept}")


@pytest.mark.parametrize("forever", ["files", "trash"])
async def test_a_reused_link_leaves_nothing_behind_and_other_files_alone(
    forever: str,
    alice: Person,
    bucket: Bucket,
    session: AsyncSession,
    storage_settings: Settings,
) -> None:
    kept = await alice.file()
    ticket = (await alice.call("POST", "/uploads", {"name": "b.txt", "size": SIZE})).json()
    file_id = ticket["file_id"]
    key = f"users/sub-alice/{file_id}"

    async def put() -> None:
        url, headers = ticket["upload_url"], ticket["headers"]
        assert (await alice.storage.put(url, content=BODY, headers=headers)).status_code == 200

    async def age(by: timedelta) -> None:
        await session.execute(update(Node).values(created_at=Node.created_at - by))
        await session.commit()

    await put()
    assert (await alice.call("POST", f"/uploads/{file_id}/complete")).status_code == 200
    if forever == "trash":
        assert (await alice.call("POST", f"/nodes/{file_id}/trash")).status_code < 300
    assert (await alice.call("DELETE", f"/{forever}/{file_id}")).status_code < 300
    assert not bucket.has(key)

    await put()  # the same link again, after the bytes were given back
    await age(timedelta(minutes=30))
    await run_job(session, storage_settings)
    assert not bucket.has(key)

    await put()  # stands for a slow PUT that ends after that run
    await age(timedelta(days=2))
    await run_job(session, storage_settings)
    assert not bucket.has(key)

    assert bucket.has(f"users/sub-alice/{kept}")
    assert await alice.listed() == {kept}
    assert await used(session) == {"sub-alice": (SIZE, 0)}
