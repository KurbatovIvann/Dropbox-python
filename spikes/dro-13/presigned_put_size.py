"""DRO-13 spike: does an S3-compatible store enforce the Content-Length signed into a presigned PUT?

Throwaway script, not part of the app. It presigns PUT URLs with boto3 the way the backend will
(ADR-004: bytes never pass through FastAPI) and then plays a hostile client against them.

Run (credentials come only from the environment and are never printed):

    S3_ENDPOINT=http://127.0.0.1:9000 S3_ACCESS_KEY=dbx S3_SECRET_KEY=dbx-local-only \
    S3_BUCKET=dbx-local S3_REGION=us-east-1 \
    uv run --no-project --with boto3 python spikes/dro-13/presigned_put_size.py

For Cloudflare R2 use S3_ENDPOINT=https://<account>.r2.cloudflarestorage.com, S3_REGION=auto and
the dbx-preview bucket with its preview-only token. Every test object is deleted at the end.
"""

from __future__ import annotations

import http.client
import os
import socket
import ssl
import sys
import uuid
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import boto3
from botocore.client import Config

MIB = 1024 * 1024
SIGNED_SIZE = 1 * MIB


@dataclass
class Outcome:
    case: str
    status: str
    stored_bytes: int | None


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"missing environment variable {name}")
    return value


def make_client():  # type: ignore[no-untyped-def]
    return boto3.client(
        "s3",
        endpoint_url=env("S3_ENDPOINT"),
        aws_access_key_id=env("S3_ACCESS_KEY"),
        aws_secret_access_key=env("S3_SECRET_KEY"),
        aws_session_token=os.environ.get("S3_SESSION_TOKEN") or None,
        region_name=os.environ.get("S3_REGION", "auto"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def presign(s3, bucket: str, key: str, signed_length: int | None) -> str:  # type: ignore[no-untyped-def]
    params: dict[str, object] = {"Bucket": bucket, "Key": key}
    if signed_length is not None:
        params["ContentLength"] = signed_length
    url: str = s3.generate_presigned_url("put_object", Params=params, ExpiresIn=300)
    return url


def signed_headers(url: str) -> str:
    return parse_qs(urlsplit(url).query).get("X-Amz-SignedHeaders", ["?"])[0]


def connection(url: str) -> http.client.HTTPConnection:
    parts = urlsplit(url)
    if parts.scheme == "https":
        return http.client.HTTPSConnection(parts.netloc, timeout=60)
    return http.client.HTTPConnection(parts.netloc, timeout=60)


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


def put_honest(url: str, body: bytes) -> str:
    """Normal client: the Content-Length header matches the body."""
    conn = connection(url)
    conn.request("PUT", path_of(url), body=body, headers={"Content-Length": str(len(body))})
    resp = conn.getresponse()
    text = resp.read()[:200].decode(errors="replace")
    conn.close()
    return f"{resp.status} {error_code(text)}"


def put_chunked(url: str, body: bytes) -> str:
    """No Content-Length at all: Transfer-Encoding: chunked."""
    conn = connection(url)

    def chunks():  # type: ignore[no-untyped-def]
        for i in range(0, len(body), 256 * 1024):
            yield body[i : i + 256 * 1024]

    conn.request("PUT", path_of(url), body=chunks(), encode_chunked=True)
    resp = conn.getresponse()
    text = resp.read()[:200].decode(errors="replace")
    conn.close()
    return f"{resp.status} {error_code(text)}"


def put_lying(url: str, claimed: int, body: bytes) -> str:
    """Raw socket: claim `claimed` bytes in the header, then send all of `body`."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    raw = socket.create_connection((parts.hostname, port), timeout=60)
    sock: socket.socket = raw
    if parts.scheme == "https":
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        sock = context.wrap_socket(raw, server_hostname=parts.hostname)
    head = (
        f"PUT {path_of(url)} HTTP/1.1\r\nHost: {parts.netloc}\r\n"
        f"Content-Length: {claimed}\r\nConnection: close\r\n\r\n"
    )
    try:
        sock.sendall(head.encode() + body)
    except OSError as exc:  # server may close early
        return f"send error {type(exc).__name__}"
    data = b""
    try:
        while chunk := sock.recv(65536):
            data += chunk
    except OSError:
        pass
    sock.close()
    first = data.split(b"\r\n", 1)[0].decode(errors="replace")
    return f"{first.removeprefix('HTTP/1.1 ')} {error_code(data.decode(errors='replace'))}".strip()


def error_code(text: str) -> str:
    start = text.find("<Code>")
    end = text.find("</Code>")
    return text[start + 6 : end] if start != -1 and end != -1 else ""


def stored_size(s3, bucket: str, key: str) -> int | None:  # type: ignore[no-untyped-def]
    try:
        size: int = s3.head_object(Bucket=bucket, Key=key)["ContentLength"]
    except Exception:
        return None
    return size


def main() -> None:
    s3 = make_client()
    bucket = env("S3_BUCKET")
    prefix = f"spike-dro-13/{uuid.uuid4().hex}"
    one = os.urandom(SIGNED_SIZE)
    two = os.urandom(2 * SIGNED_SIZE)
    half = one[: SIGNED_SIZE // 2]

    cases = [
        ("1. signed 1 MiB, send 1 MiB (control)", True, lambda u: put_honest(u, one)),
        ("2. signed 1 MiB, send 2 MiB, honest header", True, lambda u: put_honest(u, two)),
        ("3. signed 1 MiB, send 0.5 MiB, honest header", True, lambda u: put_honest(u, half)),
        ("4. signed 1 MiB, send 2 MiB chunked (no CL)", True, lambda u: put_chunked(u, two)),
        (
            "5. signed 1 MiB, header 1 MiB, send 2 MiB",
            True,
            lambda u: put_lying(u, SIGNED_SIZE, two),
        ),
        ("6. NOT signed, send 2 MiB (baseline)", False, lambda u: put_honest(u, two)),
    ]

    endpoint_host = urlsplit(env("S3_ENDPOINT")).hostname
    print(f"endpoint host: {endpoint_host}, bucket: {bucket}, prefix: {prefix}")
    keys: list[str] = []
    results: list[Outcome] = []
    for i, (name, sign, attempt) in enumerate(cases, start=1):
        key = f"{prefix}/case-{i}"
        keys.append(key)
        url = presign(s3, bucket, key, SIGNED_SIZE if sign else None)
        print(f"case {i} X-Amz-SignedHeaders: {signed_headers(url)}")
        status = attempt(url)
        results.append(Outcome(name, status, stored_size(s3, bucket, key)))

    width = max(len(r.case) for r in results)
    print(f"\n{'case'.ljust(width)} | response | stored bytes")
    for r in results:
        stored = "none" if r.stored_bytes is None else str(r.stored_bytes)
        print(f"{r.case.ljust(width)} | {r.status} | {stored}")

    for key in keys:
        s3.delete_object(Bucket=bucket, Key=key)
    left = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("KeyCount", 0)
    print(f"\ncleanup: {left} test objects left under {prefix}")


if __name__ == "__main__":
    main()
