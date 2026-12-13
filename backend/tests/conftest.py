from collections.abc import AsyncIterator, Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dbx.main import create_app
from dbx.repositories.probes import DependencyProbe, ProbeResult
from dbx.services.health import HealthService, get_health_service


class FakeProbe:
    def __init__(self, name: str, *, ok: bool, reason: str | None = None) -> None:
        self.name = name
        self._result = ProbeResult(name, ok=ok, reason=reason)

    async def check(self) -> ProbeResult:
        return self._result


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def use_probes(app: FastAPI) -> Callable[[list[DependencyProbe]], None]:
    def _use(probes: list[DependencyProbe]) -> None:
        app.dependency_overrides[get_health_service] = lambda: HealthService(probes)

    return _use
