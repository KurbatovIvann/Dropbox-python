"""QA acceptance tests for DRO-80 (download a user's own file), written from the spec.

HTTP-level checks that need no server: the API runs with in-memory repositories and the real
S3Storage signer (presigning is local), so the URL that comes back is the one a browser would
get. The criteria that need real bytes from storage are in
`integration/test_download_acceptance.py`.
"""

import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from pydantic import SecretStr

from dbx.api import deps
from dbx.core.auth import TokenVerifier
from dbx.core.config import Settings, get_settings
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.storage import PresignedGet, PresignedPut, S3Storage, object_key
from dbx.services.files import FileService, get_file_service_with_storage
from dbx.services.users import CurrentUser
from tests.auth_helpers import AUDIENCE, ISSUER, JWKS_URL, FakeNeonAuth
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories

PROBLEM_JSON = "application/problem+json"
UNREACHABLE_DB = "postgresql+asyncpg://dbx:dbx@127.0.0.1:1/dbx"
ENDPOINT = "http://storage.example:9000"
BUCKET = "dbx-qa"
# RFC 5987 attr-char: what may appear unencoded in an ext-value.
ATTR_CHARS = re.compile(r"^[A-Za-z0-9!#$&+\-.^_`|~%]*$")


# ---------------------------------------------------------------- fixtures and helpers


class SpyStorage:
    """The real signer, recording every call; any storage I/O fails the test."""

    def __init__(self) -> None:
        self._real = S3Storage.from_settings(
            Settings(
                _env_file=None,
                storage_endpoint_url=ENDPOINT,
                storage_bucket=BUCKET,
                storage_access_key_id="qa-key",
                storage_secret_access_key=SecretStr("qa-secret"),
            )
        )
        self.gets: list[tuple[str, str, timedelta]] = []

    def presign_put(
        self, key: str, *, size: int, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedPut:
        raise AssertionError("download must not presign a PUT")

    def presign_get(
        self, key: str, *, filename: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet:
        self.gets.append((key, filename, expires_in))
        return self._real.presign_get(key, filename=filename, expires_in=expires_in, now=now)

    async def object_size(self, key: str) -> int | None:
        raise AssertionError("download must not read from storage")

    async def delete(self, key: str) -> None:
        raise AssertionError("download must not delete from storage")


@pytest.fixture
def db() -> FakeSession:
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


@pytest.fixture
def storage() -> SpyStorage:
    return SpyStorage()


@pytest.fixture
def who(
    app: FastAPI, db: FakeSession, storage: SpyStorage, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Requests act as the signed-in user named in who["id"] (default alice)."""
    use_fake_repositories(monkeypatch)
    current = {"id": "alice"}
    app.dependency_overrides[deps.current_user] = lambda: CurrentUser(
        current["id"], f"{current['id']}@example.com"
    )
    app.dependency_overrides[get_file_service_with_storage] = lambda: FileService(
        db,  # type: ignore[arg-type]
        storage,  # type: ignore[arg-type]
        clock=lambda: NOW,
    )
    return current


def add_file(
    db: FakeSession,
    owner: str = "alice",
    name: str = "report.pdf",
    status: NodeStatus = NodeStatus.READY,
) -> uuid.UUID:
    file_id = uuid.uuid4()
    db.nodes[file_id] = Node(
        id=file_id,
        owner_id=owner,
        kind=NodeKind.FILE,
        name=name,
        size=42,
        content_type="application/pdf",
        storage_key=object_key(owner, file_id),
        status=status,
        created_at=NOW,
    )
    return file_id


async def download(client: AsyncClient, file_id: object, **kwargs: Any) -> Response:
    return await client.get(f"/api/v1/files/{file_id}/download", **kwargs)


def disposition_of(url: str) -> str:
    values = parse_qs(urlsplit(url).query)["response-content-disposition"]
    assert len(values) == 1
    return values[0]


def filename_star(disposition: str) -> str:
    """The decoded RFC 6266 / RFC 5987 `filename*` value, checked for a valid encoding."""
    match = re.search(r"filename\*=UTF-8''([^;\s]*)", disposition, flags=re.IGNORECASE)
    assert match, disposition
    assert ATTR_CHARS.match(match.group(1)), match.group(1)
    return unquote(match.group(1), encoding="utf-8", errors="strict")


def assert_not_found(response: Response) -> None:
    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    body = response.json()
    assert body["status"] == 404
    assert body["title"]


# ---------------------------------------------------------------- AC1: a ready file -> link

NAMES = [
    "report.pdf",
    "my report (v2).pdf",
    "Отчёт за 2026.pdf",
    "日本語 ファイル.txt",
    'a "quoted" \\name.txt',
    "emoji 🎉.png",
    "semi;colon,comma=eq.txt",
    "100% done.txt",
]


@pytest.mark.usefixtures("who")
async def test_ac1_ready_file_returns_200_with_url_and_expires_at_only(
    client: AsyncClient, db: FakeSession
) -> None:
    file_id = add_file(db)

    response = await download(client, file_id)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"url", "expires_at"}
    assert isinstance(body["url"], str)
    assert isinstance(body["expires_at"], str)


@pytest.mark.usefixtures("who")
async def test_ac1_expires_at_is_utc_and_5_minutes_from_now(
    client: AsyncClient, db: FakeSession
) -> None:
    response = await download(client, add_file(db))

    raw = response.json()["expires_at"]
    expires_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    assert expires_at.utcoffset() == timedelta(0), raw
    assert expires_at == NOW + timedelta(minutes=5)


@pytest.mark.usefixtures("who")
async def test_ac1_url_is_a_presigned_get_valid_for_5_minutes_on_the_owners_object(
    client: AsyncClient, db: FakeSession, storage: SpyStorage
) -> None:
    file_id = add_file(db)

    url = urlsplit((await download(client, file_id)).json()["url"])

    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}" == ENDPOINT
    assert url.path == f"/{BUCKET}/{object_key('alice', file_id)}"
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["X-Amz-Expires"] == ["300"]
    assert query["X-Amz-Signature"][0]
    assert len(storage.gets) == 1
    assert storage.gets[0][2] == timedelta(minutes=5)


@pytest.mark.usefixtures("who")
@pytest.mark.parametrize("name", NAMES)
async def test_ac1_url_makes_storage_send_attachment_with_the_original_name(
    client: AsyncClient, db: FakeSession, name: str
) -> None:
    response = await download(client, add_file(db, name=name))

    disposition = disposition_of(response.json()["url"])
    assert disposition.split(";")[0].strip().lower() == "attachment"
    assert filename_star(disposition) == name
    # The ASCII fallback for old clients is a valid quoted-string of printable ASCII.
    fallback = re.search(r'(?:^|;)\s*filename="((?:[^"\\]|\\.)*)"', disposition)
    assert fallback, disposition
    assert all(" " <= c <= "~" for c in fallback.group(1)), fallback.group(1)


@pytest.mark.usefixtures("who")
async def test_ac1_ascii_name_survives_in_the_fallback_too(
    client: AsyncClient, db: FakeSession
) -> None:
    response = await download(client, add_file(db, name="report-2026.pdf"))

    assert 'filename="report-2026.pdf"' in disposition_of(response.json()["url"])


def test_ac1_contract_is_in_the_openapi_schema(app: FastAPI) -> None:
    schema = app.openapi()
    operation = schema["paths"]["/api/v1/files/{file_id}/download"]["get"]
    ok = operation["responses"]["200"]["content"]["application/json"]["schema"]
    ref = ok["$ref"].rsplit("/", 1)[-1]
    model = schema["components"]["schemas"][ref]

    assert set(model["properties"]) == {"url", "expires_at"}
    assert set(model["required"]) == {"url", "expires_at"}
    assert model["properties"]["expires_at"]["format"] == "date-time"
    assert "404" in operation["responses"]


# ---------------------------------------------------------------- AC2: not a ready file of yours


def _foreign(db: FakeSession) -> uuid.UUID:
    return add_file(db, owner="bob")


def _pending(db: FakeSession) -> uuid.UUID:
    return add_file(db, status=NodeStatus.PENDING)


def _deleted(db: FakeSession) -> uuid.UUID:
    file_id = add_file(db)
    db.nodes[file_id].deleted_at = NOW
    return file_id


def _trashed(db: FakeSession) -> uuid.UUID:
    file_id = add_file(db)
    db.nodes[file_id].trashed_at = NOW
    db.nodes[file_id].trash_root_id = file_id
    return file_id


def _unknown(db: FakeSession) -> uuid.UUID:
    return uuid.uuid4()


NOT_YOURS = {
    "another-users": _foreign,
    "pending": _pending,
    "deleted": _deleted,
    "trashed": _trashed,
    "does-not-exist": _unknown,
}


@pytest.mark.usefixtures("who")
@pytest.mark.parametrize("case", list(NOT_YOURS), ids=list(NOT_YOURS))
async def test_ac2_is_404_problem_json_and_nothing_is_signed(
    client: AsyncClient, db: FakeSession, storage: SpyStorage, case: str
) -> None:
    add_file(db)  # alice has a ready file too, so the store is not empty
    file_id = NOT_YOURS[case](db)

    response = await download(client, file_id)

    assert_not_found(response)
    assert "url" not in response.json()
    assert storage.gets == []


@pytest.mark.usefixtures("who")
async def test_ac2_every_404_is_identical_so_nothing_hints_that_the_file_exists(
    client: AsyncClient, db: FakeSession
) -> None:
    responses = {case: await download(client, make(db)) for case, make in NOT_YOURS.items()}

    for response in responses.values():
        assert_not_found(response)
    bodies = {case: r.json() for case, r in responses.items()}
    reference = bodies["does-not-exist"]
    for case, body in bodies.items():
        assert set(body) == set(reference), case
        for key, value in body.items():
            if value == reference[key]:
                continue
            # A field may differ only by echoing the caller's own request path.
            path = str(responses[case].request.url.path)
            assert value == path, (case, key, value)
    headers = {case: dict(r.headers) for case, r in responses.items()}
    for case, h in headers.items():
        h.pop("content-length", None)
        ref = dict(headers["does-not-exist"])
        ref.pop("content-length", None)
        assert h == ref, case


@pytest.mark.usefixtures("who")
async def test_ac2_owner_of_the_file_still_gets_it_while_others_get_404(
    client: AsyncClient, db: FakeSession, who: dict[str, str]
) -> None:
    file_id = add_file(db, owner="alice")

    who["id"] = "bob"
    theirs = await download(client, file_id)
    who["id"] = "alice"
    mine = await download(client, file_id)

    assert_not_found(theirs)
    assert mine.status_code == 200, mine.text


# ---------------------------------------------------------------- AC3: no or invalid token


@pytest.fixture
def neon(app: FastAPI, monkeypatch: pytest.MonkeyPatch, storage: SpyStorage) -> FakeNeonAuth:
    fake = FakeNeonAuth()
    verifier = fake.verifier()
    get: Callable[[str, str, str], TokenVerifier] = lambda *_: verifier  # noqa: E731
    monkeypatch.setattr(deps, "get_verifier", get)
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        database_url=UNREACHABLE_DB,
        auth_jwks_url=JWKS_URL,
        auth_issuer=ISSUER,
        auth_audience=AUDIENCE,
        allowed_emails="alice@example.com",
    )
    app.dependency_overrides[get_file_service_with_storage] = lambda: FileService(
        FakeSession(),  # type: ignore[arg-type]
        storage,  # type: ignore[arg-type]
        clock=lambda: NOW,
    )
    return fake


BAD_TOKENS: dict[str, Any] = {
    "no-token": lambda neon: {},
    "empty-bearer": lambda neon: {"Authorization": "Bearer "},
    "not-a-jwt": lambda neon: {"Authorization": "Bearer not-a-jwt"},
    "basic-scheme": lambda neon: {"Authorization": "Basic YWxpY2U6c2VjcmV0"},
    "expired": lambda neon: {
        "Authorization": "Bearer "
        + neon.token(iat=int(time.time()) - 3600, exp=int(time.time()) - 600)
    },
    "wrong-signature": lambda neon: {
        "Authorization": "Bearer " + FakeNeonAuth(kid=neon.kid).token()
    },
    "wrong-audience": lambda neon: {
        "Authorization": "Bearer " + neon.token(aud="https://evil.example")
    },
}


@pytest.mark.parametrize("case", list(BAD_TOKENS), ids=list(BAD_TOKENS))
async def test_ac3_no_or_invalid_token_is_401_problem_json(
    client: AsyncClient, neon: FakeNeonAuth, storage: SpyStorage, case: str
) -> None:
    response = await download(client, uuid.uuid4(), headers=BAD_TOKENS[case](neon))

    assert response.status_code == 401, response.text
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["status"] == 401
    assert response.json()["title"]
    assert storage.gets == []


# ---------------------------------------------------------------- AC4: the endpoint only signs


@pytest.mark.usefixtures("who")
async def test_ac4_endpoint_only_signs_no_bytes_no_storage_io_no_redirect(
    client: AsyncClient, db: FakeSession, storage: SpyStorage
) -> None:
    file_id = add_file(db)

    response = await download(client, file_id, follow_redirects=False)

    # 200 JSON, not a redirect and not a body of file bytes; the URL points at storage.
    assert response.status_code == 200, response.text
    assert "location" not in response.headers
    assert "content-disposition" not in response.headers
    assert response.headers["content-type"].startswith("application/json")
    assert urlsplit(response.json()["url"]).netloc != urlsplit(str(response.url)).netloc
    # SpyStorage fails on any read, write or delete: only one signature was made.
    assert storage.gets == [(object_key("alice", file_id), "report.pdf", timedelta(minutes=5))]


@pytest.mark.usefixtures("who")
async def test_ac4_each_call_signs_a_fresh_link_relative_to_its_own_clock(
    app: FastAPI, client: AsyncClient, db: FakeSession, storage: SpyStorage
) -> None:
    file_id = add_file(db)
    later = NOW + timedelta(hours=1)
    first = (await download(client, file_id)).json()
    app.dependency_overrides[get_file_service_with_storage] = lambda: FileService(
        db,  # type: ignore[arg-type]
        storage,  # type: ignore[arg-type]
        clock=lambda: later,
    )

    second = (await download(client, file_id)).json()

    assert datetime.fromisoformat(first["expires_at"].replace("Z", "+00:00")) == NOW + timedelta(
        minutes=5
    )
    assert datetime.fromisoformat(second["expires_at"].replace("Z", "+00:00")) == later.astimezone(
        UTC
    ) + timedelta(minutes=5)
