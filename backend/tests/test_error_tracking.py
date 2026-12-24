"""What leaves the API for Sentry when something breaks (DRO-126)."""

import json
import uuid
from collections.abc import Iterator

import pytest
import sentry_sdk
from httpx import ASGITransport, AsyncClient
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from dbx.api import deps
from dbx.core.config import Settings
from dbx.main import create_app

DSN = "https://key@sentry.test/1"
SECRETS = ("alice@example.com", "salary.pdf", "sig=abc", "203.0.113.7", "eyJhbGciOi", "f-123")


class Sent(Transport):
    """Keeps what would go over the network."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[Sent]:
    transport = Sent()
    monkeypatch.setattr("sentry_sdk.client.make_transport", lambda _: transport)
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


async def break_the_api(settings: Settings) -> int:
    app = create_app(settings)

    @app.get("/files/{file_id}")
    async def broken(file_id: str) -> None:
        email = "alice@example.com"
        try:
            raise KeyError(f"{email} {file_id}")
        except KeyError as exc:
            raise ValueError("salary.pdf https://storage.test/x?sig=abc") from exc

    transport = ASGITransport(app=app, raise_app_exceptions=False, client=("203.0.113.7", 1))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(
            "/files/f-123?name=salary.pdf", headers={"Authorization": "Bearer eyJhbGciOi"}
        )
    return response.status_code


async def test_an_unhandled_error_is_sent_with_the_place_and_without_the_person(
    sent: Sent,
) -> None:
    settings = Settings(_env_file=None, sentry_dsn=DSN, release="110f609", environment="production")

    assert await break_the_api(settings) == 500

    (envelope,) = sent.envelopes
    event = envelope.get_event()
    assert event is not None
    assert (event["release"], event["environment"]) == ("110f609", "production")
    assert event["tags"] == {"route": "GET /files/{file_id}"}
    cause, error = event["exception"]["values"]
    assert (cause["type"], error["type"]) == ("KeyError", "ValueError")
    assert error["stacktrace"]["frames"][-1]["function"] == "broken"
    text = json.dumps(event) + json.dumps(envelope.headers, default=str)
    assert [secret for secret in SECRETS if secret in text] == []


async def test_without_a_dsn_nothing_is_sent(sent: Sent) -> None:
    assert await break_the_api(Settings(_env_file=None)) == 500

    assert sent.envelopes == []


@pytest.mark.parametrize("dsn", ["https://sentry.test/1", '"https://key@sentry.test/1"'])
async def test_a_malformed_dsn_does_not_stop_the_api(
    dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    assert await break_the_api(Settings(_env_file=None, sentry_dsn=dsn)) == 500

    assert not sentry_sdk.is_initialized()
    assert "SENTRY_DSN is malformed" in caplog.text
    assert "sentry.test" not in caplog.text


async def test_the_route_of_a_real_router_has_no_ids(sent: Sent) -> None:
    app = create_app(Settings(_env_file=None, sentry_dsn=DSN))

    def broken() -> None:
        raise RuntimeError

    app.dependency_overrides[deps.current_user] = broken
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await client.get(f"/api/v1/files/{uuid.uuid4()}/download")

    event = sent.envelopes[0].get_event()
    assert event is not None
    assert event["tags"] == {"route": "GET /files/{file_id}/download"}
