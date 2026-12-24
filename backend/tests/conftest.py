from collections.abc import AsyncIterator, Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from dbx.api import deps
from dbx.main import create_app
from dbx.repositories.probes import DependencyProbe, ProbeResult
from dbx.services.health import HealthService
from dbx.services.users import CurrentUser
from tests.fake_repositories import NOW, FakeSession, use_fake_repositories
from tests.fake_storage import FakeStorage

pytest.register_assert_rewrite("tests.repository_contract")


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
        app.dependency_overrides[deps.get_health_service] = lambda: HealthService(probes)

    return _use


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> FakeSession:
    """An in-memory database with alice and bob; the services use the fake repositories."""
    use_fake_repositories(monkeypatch)
    session = FakeSession()
    session.add_user("alice")
    session.add_user("bob")
    return session


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def signed_in(app: FastAPI, db: FakeSession, storage: FakeStorage) -> dict[str, str]:
    """The whole API on the fakes, at the time `NOW`. Requests act as the user under "id": alice,
    until a test changes it."""
    user = {"id": "alice"}
    app.dependency_overrides |= {
        deps.current_user: lambda: CurrentUser(user["id"], f"{user['id']}@example.com"),
        deps.get_session: lambda: db,
        deps.get_storage: lambda: storage,
        deps.get_clock: lambda: lambda: NOW,
    }
    return user
