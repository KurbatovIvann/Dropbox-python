import asyncio
from collections.abc import AsyncIterator

import pytest

from dbx.repositories.probes import TcpProbe
from dbx.services.health import HealthService
from tests.conftest import FakeProbe


@pytest.fixture
async def listening_port() -> AsyncIterator[int]:
    server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    port: int = server.sockets[0].getsockname()[1]
    async with server:
        yield port


async def test_tcp_probe_ok_when_host_accepts_connections(listening_port: int) -> None:
    probe = TcpProbe("postgres", f"postgresql+asyncpg://u:p@127.0.0.1:{listening_port}/db", 1.0)

    result = await probe.check()

    assert result.ok
    assert result.reason is None


async def test_tcp_probe_fails_when_not_configured() -> None:
    result = await TcpProbe("storage", "", 1.0).check()

    assert not result.ok
    assert result.reason == "not configured"


async def test_tcp_probe_fails_when_port_is_closed(listening_port: int) -> None:
    # Grab a free port, then close it so nothing listens there.
    server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    port: int = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()

    result = await TcpProbe("storage", f"http://127.0.0.1:{port}", 1.0).check()

    assert not result.ok
    assert result.reason is not None


@pytest.mark.parametrize("url", ["not a url", "ftp://host/path"])
async def test_tcp_probe_rejects_bad_urls(url: str) -> None:
    result = await TcpProbe("storage", url, 1.0).check()

    assert not result.ok


async def test_health_service_runs_all_probes() -> None:
    service = HealthService([FakeProbe("a", ok=True), FakeProbe("b", ok=False, reason="x")])

    results = await service.readiness()

    assert [(r.name, r.ok) for r in results] == [("a", True), ("b", False)]
    assert service.liveness() == {"status": "ok"}
