"""DRO-114 acceptance: what a stranger with an unverified email can and cannot do."""

import os

import httpx
import pytest
from httpx import AsyncClient

from tests.auth_helpers import FakeNeonAuth
from tests.integration.test_trash_acceptance import Person, alice
from tests.integration.test_uploads import bucket, neon, storage_http

__all__ = ["alice", "bucket", "neon", "storage_http"]  # fixtures

pytestmark = pytest.mark.skipif(
    os.environ.get("DBX_INTEGRATION") != "1",
    reason="needs DBX_INTEGRATION=1 with Postgres and MinIO",
)


async def test_a_stranger_who_types_somebody_elses_email_gets_only_an_own_empty_account(
    client: AsyncClient, neon: FakeNeonAuth, storage_http: httpx.AsyncClient, alice: Person
) -> None:
    hers = await alice.file()
    email = (await alice.call("GET", "/me")).json()["email"]

    def signed_in(*, verified: bool) -> Person:
        token = neon.token(sub="sub-stranger", email=email, emailVerified=verified)
        return Person(client, storage_http, {"Authorization": f"Bearer {token}"})

    stranger = signed_in(verified=False)
    me = (await stranger.call("GET", "/me")).json()
    assert (me["email_verified"], me["used_bytes"]) == (False, 0)
    assert me["quota_bytes"] == 250 * 1024**2
    assert await stranger.listed() == set()
    for method, path in [
        ("GET", f"/files/{hers}/download"),
        ("DELETE", f"/files/{hers}"),
        ("POST", f"/nodes/{hers}/trash"),
    ]:
        assert (await stranger.call(method, path)).status_code == 404, path

    # An own file works at once; a public link only after the email is confirmed.
    own = await stranger.file()
    assert (await stranger.call("GET", f"/files/{own}/download")).status_code == 200
    link = {"days": 1}
    assert (await stranger.call("POST", f"/nodes/{own}/link", link)).status_code == 403
    confirmed = signed_in(verified=True)
    assert (await confirmed.call("POST", f"/nodes/{own}/link", link)).status_code == 201
    assert await alice.listed() == {hers}
