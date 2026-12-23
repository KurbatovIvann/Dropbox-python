"""DRO-122 acceptance: the cleanup never holds up the visitor, and never counts twice."""

import asyncio
import os
from collections.abc import MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings
from dbx.jobs import sweep_uploads
from dbx.repositories.models import Node, User
from dbx.repositories.storage import S3Storage
from dbx.services.cleanup import WINDOW, RequestCleanup
from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_trash_acceptance import SIZE, Person, alice, bob
from tests.integration.test_uploads import Bucket, auth, bucket, neon, storage_http

__all__ = ["alice", "bob", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


async def test_the_whole_answer_is_sent_before_storage_is_touched(
    app: FastAPI,
    alice: Person,
    neon: FakeNeonAuth,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled = await alice.start()
    await alice.call("DELETE", f"/uploads/{cancelled}")
    await session.execute(update(Node).values(created_at=Node.created_at - timedelta(minutes=30)))
    await session.commit()
    events: list[str] = []
    real = S3Storage.object_size

    async def noted(self: S3Storage, key: str) -> int | None:
        events.append("storage")
        return await real(self, key)

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            events.append(str(message["status"]))
        elif message["type"] == "http.response.body" and not message.get("more_body"):
            events.append("answered")

    monkeypatch.setattr(S3Storage, "object_size", noted)
    headers = [(k.lower().encode(), v.encode()) for k, v in auth(neon).items()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/me",
        "raw_path": b"/api/v1/me",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    await app(scope, receive, send)

    assert events[:2] == ["200", "answered"]
    assert set(events[2:]) == {"storage"}


async def test_cleanups_and_the_job_together_give_back_once_and_keep_live_files(
    alice: Person,
    bob: Person,
    bucket: Bucket,
    session: AsyncSession,
    storage_settings: Settings,
) -> None:
    kept = {who.headers["Authorization"]: await who.file() for who in (alice, bob)}
    for who in (alice, bob):
        folder = await who.folder("Old")
        for _ in range(3):
            await who.file(folder)
        assert (await who.call("POST", f"/nodes/{folder}/trash")).status_code == 204
        assert (await who.call("DELETE", f"/uploads/{await who.start()}")).status_code == 204
    long_ago = timedelta(days=31)
    await session.execute(
        update(Node).values(
            created_at=Node.created_at - long_ago, trashed_at=Node.trashed_at - long_ago
        )
    )
    await session.commit()

    now = datetime.now(UTC)
    # Different windows, so that both cleanups really run, next to the scheduled job.
    await asyncio.gather(
        RequestCleanup(storage_settings, lambda: now).run(),
        RequestCleanup(storage_settings, lambda: now + WINDOW).run(),
        sweep_uploads.sweep(storage_settings),
    )

    rows = await session.execute(select(User.id, User.used_bytes, User.reserved_bytes))
    assert sorted(tuple(row) for row in rows) == [("sub-alice", SIZE, 0), ("sub-bob", SIZE, 0)]
    for who, name in ((alice, "sub-alice"), (bob, "sub-bob")):
        file_id = kept[who.headers["Authorization"]]
        assert await who.listed() == {file_id}
        assert await who.trash() == []
        assert bucket.has(f"users/{name}/{file_id}")
