import pytest

from dbx.repositories.probes import StorageProbe
from dbx.services.health import HealthService
from tests.conftest import FakeProbe
from tests.fake_storage import FakeStorage


async def test_storage_probe_ok_when_the_bucket_answers() -> None:
    result = await StorageProbe("storage", FakeStorage(), 1.0).check()

    assert result.ok
    assert result.reason is None


@pytest.mark.parametrize("error", ["HTTP 404", "HTTP 403", "EndpointConnectionError"])
async def test_storage_probe_reports_the_error_code(error: str) -> None:
    storage = FakeStorage()
    storage.error = error

    result = await StorageProbe("storage", storage, 1.0).check()

    assert not result.ok
    assert result.reason == error


async def test_storage_probe_times_out() -> None:
    storage = FakeStorage()
    storage.hang = True

    result = await StorageProbe("storage", storage, 0.01).check()

    assert (result.ok, result.reason) == (False, "timeout")


async def test_health_service_runs_all_probes() -> None:
    service = HealthService([FakeProbe("a", ok=True), FakeProbe("b", ok=False, reason="x")])

    results = await service.readiness()

    assert [(r.name, r.ok) for r in results] == [("a", True), ("b", False)]
    assert service.liveness() == {"status": "ok"}
