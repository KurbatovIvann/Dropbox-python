"""Downloads through a public link, against Postgres and MinIO (DRO-111)."""

import asyncio
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import ShareLink
from dbx.services.links import MAX_DOWNLOADS
from tests.integration.test_trash_acceptance import SIZE, Person, alice
from tests.integration.test_uploads import BODY, bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)

NAME = "Сторінка «1».html"


@pytest.fixture
async def token(alice: Person) -> str:
    """A link to a page that would run a script if a browser showed it."""
    body = {"name": NAME, "size": SIZE, "content_type": "text/html"}
    ticket = (await alice.call("POST", "/uploads", body)).json()
    await alice.storage.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    await alice.call("POST", f"/uploads/{ticket['file_id']}/complete")
    link = await alice.call("POST", f"/nodes/{ticket['file_id']}/link", {"days": 1})
    assert link.status_code == 201, link.text
    return str(link.json()["token"])


async def download(person: Person, token: str, address: str = "203.0.113.1") -> httpx.Response:
    """As a stranger: no token of their own."""
    return await person.client.post(
        f"/api/v1/public/links/{token}/download", headers={"x-vercel-forwarded-for": address}
    )


def private(response: httpx.Response) -> bool:
    names = ("cache-control", "x-robots-tag", "referrer-policy")
    return [response.headers.get(n) for n in names] == ["no-store", "noindex", "no-referrer"]


async def count(session: AsyncSession) -> int:
    result = (await session.scalars(select(ShareLink.download_count))).one()
    await session.commit()
    return result


async def set_link(session: AsyncSession, **values: object) -> None:
    await session.execute(update(ShareLink).values(**values))
    await session.commit()


async def test_a_stranger_saves_the_file_and_never_opens_it(
    alice: Person, token: str, session: AsyncSession
) -> None:
    before = datetime.now(UTC)

    response = await download(alice, token)

    assert response.status_code == 200, response.text
    assert private(response)
    left = datetime.fromisoformat(response.json()["expires_at"]) - before
    assert timedelta(minutes=5) <= left < timedelta(minutes=5, seconds=10)
    file = await alice.storage.get(response.json()["url"])
    assert (file.status_code, file.content) == (200, BODY)
    assert file.headers["content-type"] == "application/octet-stream"
    assert file.headers["content-disposition"].startswith("attachment;")
    assert await count(session) == 1


async def test_a_dead_link_gives_the_404_of_the_others_and_counts_nothing(
    alice: Person, token: str, session: AsyncSession
) -> None:
    now = datetime.now(UTC)
    unknown = await download(alice, "unknown")
    assert unknown.status_code == 404
    assert private(unknown)

    for dead in ("revoked_at", "paused_at", "expires_at"):
        old = (await session.scalars(select(getattr(ShareLink, dead)))).one()
        await set_link(session, **{dead: now})
        response = await download(alice, token)
        assert response.status_code == 404, dead
        assert response.json()["detail"] == unknown.json()["detail"]
        await set_link(session, **{dead: old})
    assert await count(session) == 0
    assert (await download(alice, token)).status_code == 200


async def test_downloads_at_once_never_pass_the_limit_of_the_link(
    alice: Person, token: str, session: AsyncSession
) -> None:
    await set_link(session, download_count=MAX_DOWNLOADS - 2)

    answers = await asyncio.gather(*(download(alice, token, f"203.0.113.{n}") for n in range(1, 9)))

    assert sorted(r.status_code for r in answers) == [200] * 2 + [404] * 6
    assert await count(session) == MAX_DOWNLOADS


async def test_60_downloads_an_hour_for_an_address(
    alice: Person, token: str, session: AsyncSession
) -> None:
    assert (await download(alice, token)).status_code == 200
    await session.execute(
        text("UPDATE rate_counters SET count = 59 WHERE key LIKE 'link-download-ip:%'")
    )
    await session.commit()

    answers = [await download(alice, token) for _ in range(2)]

    assert [r.status_code for r in answers] == [200, 429]
    assert int(answers[1].headers["retry-after"]) > 0
    assert private(answers[1])
    assert (await download(alice, token, "203.0.113.2")).status_code == 200
    assert await count(session) == 3


async def test_a_malformed_report_is_private_too(alice: Person, token: str) -> None:
    response = await alice.client.post(
        f"/api/v1/public/links/{token}/report", json={"reason": "boring"}
    )

    assert response.status_code == 422
    assert private(response)


async def test_a_reported_file_gets_no_new_link(
    alice: Person, token: str, session: AsyncSession
) -> None:
    link = (await alice.call("GET", "/links")).json()["items"][0]
    await set_link(session, paused_at=datetime.now(UTC))
    other = await alice.file()

    for _ in range(2):  # the second time after its owner turned the paused link off
        refused = await alice.call("POST", f"/nodes/{link['node_id']}/link", {"days": 1})
        assert (refused.status_code, refused.json()["title"]) == (409, "Reported file")
        await alice.call("DELETE", f"/links/{link['id']}")
    assert (await alice.call("POST", f"/nodes/{other}/link", {"days": 1})).status_code == 201
