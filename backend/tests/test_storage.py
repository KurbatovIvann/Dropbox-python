"""S3Storage and storage settings without a server: presigning is local, I/O is stubbed."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.stub import Stubber
from fastapi import FastAPI
from httpx import AsyncClient

from dbx.core.config import Settings, get_settings
from dbx.core.errors import UnavailableError
from dbx.repositories.storage import (
    S3Storage,
    StorageError,
    content_disposition,
    object_key,
)

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
KEY_ID = "test-key-id"
SECRET = "test-secret"  # noqa: S105 - a fake


def storage_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "storage_endpoint_url": "http://127.0.0.1:9",
        "storage_bucket": "dbx-test",
        "storage_access_key_id": KEY_ID,
        "storage_secret_access_key": SECRET,
        **overrides,
    }
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DBX_STORAGE_ACCESS_KEY_ID",
        "DBX_STORAGE_SECRET_ACCESS_KEY",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
        "DBX_STORAGE_BUCKET",
        "DBX_STORAGE_ENDPOINT_URL",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def storage() -> S3Storage:
    return S3Storage.from_settings(storage_settings())


@pytest.fixture
def stub(storage: S3Storage) -> Iterator[Stubber]:
    with Stubber(storage._client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def test_presigned_put_signs_content_length_and_type_for_15_minutes(storage: S3Storage) -> None:
    put = storage.presign_put(
        "users/u1/f1",
        size=1234,
        content_type="text/plain",
        expires_in=timedelta(minutes=15),
        now=NOW,
    )

    url = urlsplit(put.url)
    query = parse_qs(url.query)
    assert url.path == "/dbx-test/users/u1/f1"
    assert query["X-Amz-Expires"] == ["900"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert "/auto/s3/aws4_request" in query["X-Amz-Credential"][0]
    signed = query["X-Amz-SignedHeaders"][0].split(";")
    assert {"content-length", "content-type", "host"} <= set(signed)
    assert put.headers == {"Content-Type": "text/plain"}
    assert put.expires_at == NOW + timedelta(minutes=15)


def test_presigned_get_signs_an_attachment_disposition_for_5_minutes(storage: S3Storage) -> None:
    get = storage.presign_get(
        "users/u1/f1", filename="Отчёт.pdf", expires_in=timedelta(minutes=5), now=NOW
    )

    url = urlsplit(get.url)
    query = parse_qs(url.query)
    assert url.path == "/dbx-test/users/u1/f1"
    assert query["X-Amz-Expires"] == ["300"]
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["response-content-disposition"] == [content_disposition("Отчёт.pdf")]
    assert get.expires_at == NOW + timedelta(minutes=5)


@pytest.mark.parametrize(
    ("name", "header"),
    [
        ("a.txt", "attachment; filename=\"a.txt\"; filename*=UTF-8''a.txt"),
        (
            "my report (v2).pdf",
            'attachment; filename="my report (v2).pdf"; '
            "filename*=UTF-8''my%20report%20%28v2%29.pdf",
        ),
        (
            "Отчёт.pdf",
            'attachment; filename="_____.pdf"; '
            "filename*=UTF-8''%D0%9E%D1%82%D1%87%D1%91%D1%82.pdf",
        ),
        ("日本.txt", "attachment; filename=\"__.txt\"; filename*=UTF-8''%E6%97%A5%E6%9C%AC.txt"),
        (
            'say "hi"\\.txt',
            "attachment; filename=\"say _hi__.txt\"; filename*=UTF-8''say%20%22hi%22%5C.txt",
        ),
        (
            "tab\there;x=1",
            "attachment; filename=\"tab_here;x=1\"; filename*=UTF-8''tab%09here%3Bx%3D1",
        ),
    ],
)
def test_content_disposition_follows_rfc_6266(name: str, header: str) -> None:
    assert content_disposition(name) == header


def test_object_key_never_contains_the_file_name() -> None:
    assert object_key("sub-1", "6f1c") == "users/sub-1/6f1c"


async def test_object_size_reads_content_length(storage: S3Storage, stub: Stubber) -> None:
    stub.add_response("head_object", {"ContentLength": 42}, {"Bucket": "dbx-test", "Key": "k"})

    assert await storage.object_size("k") == 42


async def test_object_size_is_none_for_a_missing_object(storage: S3Storage, stub: Stubber) -> None:
    stub.add_client_error("head_object", service_error_code="404", http_status_code=404)

    assert await storage.object_size("k") is None


async def test_object_size_raises_on_other_errors(storage: S3Storage, stub: Stubber) -> None:
    stub.add_client_error("head_object", service_error_code="403", http_status_code=403)

    with pytest.raises(StorageError):
        await storage.object_size("k")


async def test_delete_removes_the_object(storage: S3Storage, stub: Stubber) -> None:
    stub.add_response("delete_object", {}, {"Bucket": "dbx-test", "Key": "k"})

    await storage.delete("k")


async def test_delete_raises_on_errors(storage: S3Storage, stub: Stubber) -> None:
    stub.add_client_error("delete_object", service_error_code="AccessDenied")

    with pytest.raises(StorageError, match="AccessDenied"):
        await storage.delete("k")


async def test_check_bucket_heads_the_bucket(storage: S3Storage, stub: Stubber) -> None:
    stub.add_response("head_bucket", {}, {"Bucket": "dbx-test"})

    await storage.check_bucket()


@pytest.mark.parametrize(
    ("code", "reason"), [("404", "HTTP 404"), ("AccessDenied", "AccessDenied")]
)
async def test_check_bucket_reports_the_error_code(
    storage: S3Storage, stub: Stubber, code: str, reason: str
) -> None:
    stub.add_client_error("head_bucket", service_error_code=code, http_status_code=404)

    with pytest.raises(StorageError, match=reason):
        await storage.check_bucket()


async def test_unreachable_endpoint_is_a_storage_error() -> None:
    # Port 9 (discard) on loopback is not served: the connection is refused.
    storage = S3Storage.from_settings(storage_settings(), timeout_s=1)

    with pytest.raises(StorageError, match="EndpointConnectionError"):
        await storage.object_size("k")
    with pytest.raises(StorageError, match="EndpointConnectionError"):
        await storage.delete("k")
    with pytest.raises(StorageError, match="EndpointConnectionError"):
        await storage.check_bucket()


@pytest.mark.parametrize(
    "missing", ["storage_endpoint_url", "storage_bucket", "storage_access_key_id"]
)
def test_storage_needs_endpoint_bucket_and_keys(missing: str) -> None:
    with pytest.raises(UnavailableError):
        S3Storage.from_settings(storage_settings(**{missing: ""}))


def test_malformed_endpoint_is_a_storage_error() -> None:
    with pytest.raises(StorageError, match="invalid endpoint"):
        S3Storage.from_settings(storage_settings(storage_endpoint_url="not a url"))


def test_keys_read_the_r2_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "r2-id")
    monkeypatch.setenv("R2_SECRET_ACCESS_KEY", "r2-secret")

    settings = Settings(_env_file=None)

    assert settings.storage_access_key_id == "r2-id"
    assert settings.storage_secret_access_key.get_secret_value() == "r2-secret"
    assert "r2-secret" not in repr(settings)


def test_dbx_key_names_win_over_r2_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "r2-id")
    monkeypatch.setenv("DBX_STORAGE_ACCESS_KEY_ID", "dbx-id")

    assert Settings(_env_file=None).storage_access_key_id == "dbx-id"


async def test_readyz_storage_check_heads_the_bucket(
    app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    heads: list[str] = []

    async def fake_check(self: S3Storage) -> None:
        heads.append(self._bucket)

    monkeypatch.setattr(S3Storage, "check_bucket", fake_check)
    app.dependency_overrides[get_settings] = lambda: storage_settings(database_url="")

    response = await client.get("/api/v1/readyz")

    checks = {c["name"]: c for c in response.json()["checks"]}
    assert checks["storage"] == {"name": "storage", "ok": True, "reason": None}
    assert heads == ["dbx-test"]


async def test_readyz_explains_a_malformed_storage_endpoint(
    app: FastAPI, client: AsyncClient
) -> None:
    app.dependency_overrides[get_settings] = lambda: storage_settings(
        database_url="", storage_endpoint_url="not a url"
    )

    assert (await client.get("/healthz")).status_code == 200
    response = await client.get("/api/v1/readyz")

    checks = {c["name"]: c["reason"] for c in response.json()["checks"]}
    assert checks["storage"] == "invalid endpoint"
