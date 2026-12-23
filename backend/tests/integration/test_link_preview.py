"""The picture on the page of a public link, against Postgres and MinIO (DRO-113)."""

import os
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import Node
from dbx.services.links import MAX_DOWNLOADS, MAX_PICTURE_BYTES
from tests.integration.test_link_download import count, private, set_link
from tests.integration.test_trash_acceptance import SIZE, Person, alice
from tests.integration.test_uploads import BODY, bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


@pytest.fixture
async def token(alice: Person) -> str:
    """A link to a picture that was uploaded as a web page."""
    body = {"name": "Ridge.png", "size": SIZE, "content_type": "text/html"}
    ticket = (await alice.call("POST", "/uploads", body)).json()
    await alice.storage.put(ticket["upload_url"], content=BODY, headers=ticket["headers"])
    await alice.call("POST", f"/uploads/{ticket['file_id']}/complete")
    link = await alice.call("POST", f"/nodes/{ticket['file_id']}/link", {"days": 1})
    assert link.status_code == 201, link.text
    return str(link.json()["token"])


async def preview(person: Person, token: str, address: str = "203.0.113.1") -> httpx.Response:
    """As a stranger: no token of their own."""
    return await person.client.get(
        f"/api/v1/public/links/{token}/preview", headers={"x-vercel-forwarded-for": address}
    )


async def test_a_stranger_sees_the_picture_and_no_download_is_counted(
    alice: Person, token: str, session: AsyncSession
) -> None:
    response = await preview(alice, token)

    assert response.status_code == 200, response.text
    assert private(response)
    picture = await alice.storage.get(response.json()["url"])
    assert (picture.status_code, picture.content) == (200, BODY)
    assert picture.headers["content-type"] == "image/png"
    assert picture.headers["content-disposition"].startswith("inline;")
    assert await count(session) == 0


@pytest.mark.parametrize(
    "values",
    [
        {"name": "Ridge.svg"},
        {"name": "Ridge.html"},
        {"name": "Ridge.pdf"},
        {"name": "Ridge"},  # no extension, and it was uploaded as text/html
        {"size": MAX_PICTURE_BYTES + 1},
    ],
)
async def test_only_pictures_of_a_reasonable_size_are_shown(
    alice: Person, token: str, session: AsyncSession, values: dict[str, object]
) -> None:
    await session.execute(update(Node).values(**values))
    await session.commit()

    response = await preview(alice, token)

    assert response.status_code == 415
    assert private(response)


async def test_a_link_that_does_not_work_shows_nothing(
    alice: Person, token: str, session: AsyncSession
) -> None:
    now = datetime.now(UTC)
    unknown = await preview(alice, "unknown")
    assert unknown.status_code == 404

    dead: list[dict[str, object]] = [
        {"revoked_at": now},
        {"revoked_at": None, "paused_at": now},
        {"paused_at": None, "download_count": MAX_DOWNLOADS},
        {"download_count": 0, "expires_at": now},
    ]
    for values in dead:
        await set_link(session, **values)
        response = await preview(alice, token)
        assert (response.status_code, response.json()["detail"]) == (
            404,
            unknown.json()["detail"],
        ), values


async def test_a_picture_in_trash_is_not_shown(
    alice: Person, token: str, session: AsyncSession
) -> None:
    node_id = (await alice.call("GET", "/links")).json()["items"][0]["node_id"]
    assert (await alice.call("POST", f"/nodes/{node_id}/trash")).is_success

    assert (await preview(alice, token)).status_code == 404


async def test_120_previews_an_hour_for_an_address(
    alice: Person, token: str, session: AsyncSession
) -> None:
    assert (await preview(alice, token)).status_code == 200
    await session.execute(
        text("UPDATE rate_counters SET count = 119 WHERE key LIKE 'link-preview-ip:%'")
    )
    await session.commit()

    answers = [await preview(alice, token) for _ in range(2)]

    assert [r.status_code for r in answers] == [200, 429]
    assert int(answers[1].headers["retry-after"]) > 0
    assert (await preview(alice, token, "203.0.113.2")).status_code == 200
