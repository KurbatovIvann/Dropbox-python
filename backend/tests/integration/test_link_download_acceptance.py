"""DRO-111 acceptance: what a downloaded link can and cannot be turned into."""

import asyncio
import os
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import ShareLink
from tests.integration.test_link_download import download, token
from tests.integration.test_trash_acceptance import Person, alice
from tests.integration.test_uploads import bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http", "token"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


@pytest.mark.parametrize(
    ("parameter", "value"),
    [("response-content-type", "text/html"), ("response-content-disposition", "inline")],
)
async def test_the_address_cannot_be_changed_to_show_the_file_as_a_page(
    alice: Person, token: str, parameter: str, value: str
) -> None:
    url = urlsplit((await download(alice, token)).json()["url"])
    query = parse_qs(url.query)
    assert parameter in query  # so that storage, not the uploader, decides
    changed = urlencode({**query, parameter: [value]}, doseq=True)

    answer = await alice.storage.get(urlunsplit(url._replace(query=changed)))

    assert answer.status_code == 403


async def test_a_file_in_trash_is_not_handed_out_and_its_links_count_apart(
    alice: Person, session: AsyncSession
) -> None:
    folder = await alice.folder("Shared")
    file_id = await alice.file(folder)
    first, second = [
        (await alice.call("POST", f"/nodes/{file_id}/link", {"days": 1})).json()["token"]
        for _ in range(2)
    ]
    at_once = await asyncio.gather(*(download(alice, first, f"203.0.113.{n}") for n in range(4)))
    assert [r.status_code for r in at_once] == [200] * 4
    assert (await download(alice, second)).status_code == 200

    await alice.call("POST", f"/nodes/{folder}/trash")
    assert (await download(alice, first)).status_code == 404
    assert (await download(alice, second)).status_code == 404

    counts = await session.execute(select(ShareLink.token, ShareLink.download_count))
    assert {row[0]: row[1] for row in counts} == {first: 4, second: 1}
