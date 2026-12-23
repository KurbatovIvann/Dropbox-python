"""Object storage (R2 in the cloud, MinIO locally) through boto3's S3 client (ADR-004).

Bytes never pass through the API: the browser PUTs to and GETs from presigned URLs. The PUT
signature always covers `Content-Length` (DRO-13: without it R2 accepts a body of any size).
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol
from urllib.parse import quote

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from dbx.core.config import Settings
from dbx.core.problems import ProblemError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_MISSING = {"404", "NoSuchKey", "NotFound"}


class StorageNotConfiguredError(ProblemError):
    """Endpoint, bucket or keys are missing (503 problem+json)."""

    def __init__(self) -> None:
        super().__init__(503, detail="File storage is not configured.")


class StorageError(Exception):
    """Storage answered with an error or could not be reached."""


@dataclass(frozen=True, slots=True)
class PresignedPut:
    url: str
    headers: dict[str, str]
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class PresignedGet:
    url: str
    expires_at: datetime


class ObjectStorage(Protocol):
    """What the services need from storage; tests use an in-memory fake."""

    def presign_put(
        self, key: str, *, size: int, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedPut: ...

    def presign_get(
        self, key: str, *, filename: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet: ...

    def presign_inline(
        self, key: str, *, name: str, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet: ...

    async def object_size(self, key: str) -> int | None: ...

    async def delete(self, key: str) -> None: ...

    async def check_bucket(self) -> None: ...


def object_key(user_id: str, file_id: object) -> str:
    """`users/<user_id>/<file_id>`: the user's file name never goes into the key."""
    return f"users/{user_id}/{file_id}"


def content_disposition(filename: str) -> str:
    """`attachment` with the name twice (RFC 6266): an ASCII fallback and UTF-8 `filename*`.

    The fallback replaces anything outside printable ASCII, and `"` and `\\`, with `_`, so the
    quoted string never needs escaping. `filename*` percent-encodes every byte that is not an
    RFC 5987 attr-char, so the original name survives exactly.
    """
    fallback = "".join(c if " " <= c <= "~" and c not in '"\\' else "_" for c in filename)
    encoded = quote(filename, safe="!#$&+-.^_`|~")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


@lru_cache(maxsize=4)
def _client(
    endpoint_url: str, region: str, key_id: str, secret: str, timeout_s: float
) -> "S3Client":
    config = Config(
        signature_version="s3v4",
        region_name=region,
        s3={"addressing_style": "path"},
        connect_timeout=timeout_s,
        read_timeout=timeout_s,
        retries={"max_attempts": 2, "mode": "standard"},
    )
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        config=config,
    )


class S3Storage:
    """One bucket on an S3-compatible endpoint."""

    def __init__(self, client: "S3Client", bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    @classmethod
    def from_settings(cls, settings: Settings, timeout_s: float = 10.0) -> "S3Storage":
        if not settings.storage_configured:
            raise StorageNotConfiguredError
        try:
            client = _client(
                settings.storage_endpoint_url,
                settings.storage_region,
                settings.storage_access_key_id,
                settings.storage_secret_access_key.get_secret_value(),
                timeout_s,
            )
        except (ValueError, BotoCoreError) as exc:  # e.g. a malformed endpoint URL
            raise StorageError("invalid endpoint") from exc
        return cls(client, settings.storage_bucket)

    def presign_put(
        self, key: str, *, size: int, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedPut:
        """A PUT URL signing Content-Length = size and Content-Type (local, no I/O)."""
        url = self._client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ContentLength": size,
                "ContentType": content_type,
            },
            ExpiresIn=int(expires_in.total_seconds()),
        )
        return PresignedPut(url, {"Content-Type": content_type}, now + expires_in)

    def presign_get(
        self, key: str, *, filename: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet:
        """A GET URL whose response is saved as `filename` (local, no I/O).

        The disposition is a signed `response-content-disposition` query parameter, so storage
        sends `Content-Disposition: attachment` and the browser saves instead of rendering. The
        type is forced too: what the uploader claimed (HTML, SVG) must never decide that.
        """
        url = self._client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ResponseContentDisposition": content_disposition(filename),
                "ResponseContentType": "application/octet-stream",
            },
            ExpiresIn=int(expires_in.total_seconds()),
        )
        return PresignedGet(url, now + expires_in)

    def presign_inline(
        self, key: str, *, name: str, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet:
        """A GET URL whose answer the browser shows, as `content_type` whatever is stored.

        The signature covers both response headers, so the link cannot be changed to another
        type. The type stored with the object came from the uploader and is never used.
        """
        url = self._client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self._bucket,
                "Key": key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": f"inline; filename*=UTF-8''{quote(name, safe='')}",
            },
            ExpiresIn=int(expires_in.total_seconds()),
        )
        return PresignedGet(url, now + expires_in)

    async def object_size(self, key: str) -> int | None:
        """The stored size of the object, or None when it does not exist."""
        try:
            head = await asyncio.to_thread(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in _MISSING:
                return None
            raise StorageError(type(exc).__name__) from exc
        except BotoCoreError as exc:
            raise StorageError(type(exc).__name__) from exc
        return head["ContentLength"]

    async def delete(self, key: str) -> None:
        """Delete the object; deleting a missing object is not an error."""
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(type(exc).__name__) from exc

    async def check_bucket(self) -> None:
        """HEAD the bucket: reachable, credentials valid and the bucket exists."""
        try:
            await asyncio.to_thread(self._client.head_bucket, Bucket=self._bucket)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code") or type(exc).__name__
            raise StorageError(f"HTTP {code}" if str(code).isdigit() else str(code)) from exc
        except BotoCoreError as exc:
            raise StorageError(type(exc).__name__) from exc
