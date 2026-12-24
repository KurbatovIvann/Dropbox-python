"""Windows and IP addresses of the rate limits (DRO-110)."""

from datetime import UTC, datetime, timedelta

import pytest
from starlette.requests import Request

from dbx.api.deps import client_address
from dbx.core.errors import AppError, RateLimitedError
from dbx.services import rate_limits
from dbx.services.rate_limits import HOUR, Limit, RateLimiter
from tests.fake_repositories import FakeRateRepository, FakeSession

ONE = Limit("test", 1, HOUR, "Enough.")


class Clock:
    now = datetime(2026, 12, 23, 10, 59, 30, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def limiter(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> RateLimiter:
    monkeypatch.setattr(rate_limits, "RateRepository", FakeRateRepository)
    return RateLimiter(FakeSession(), clock)  # type: ignore[arg-type]


async def test_a_limit_ends_with_its_window(limiter: RateLimiter, clock: Clock) -> None:
    await limiter.use(ONE, "alice")
    await limiter.use(ONE, "bob")

    with pytest.raises(RateLimitedError) as exc:
        await limiter.use(ONE, "alice")

    assert (type(exc.value), exc.value.detail) == (RateLimitedError, "Enough.")
    assert exc.value.retry_after_s == 31
    clock.now += timedelta(seconds=31)
    await limiter.use(ONE, "alice")


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("203.0.113.7", " 203.0.113.7", True),
        ("203.0.113.7", "203.0.113.8", False),
        ("203.0.113.7", "::ffff:203.0.113.7", True),
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", True),
        ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
        ("", "not an address", True),
    ],
)
async def test_which_addresses_are_one_visitor(
    limiter: RateLimiter, first: str, second: str, same: bool
) -> None:
    await limiter.use_by_ip(ONE, first)
    try:
        await limiter.use_by_ip(ONE, second)
    except AppError:
        assert same
    else:
        assert not same


def request(headers: list[tuple[bytes, bytes]]) -> Request:
    return Request({"type": "http", "headers": headers, "client": ("10.0.0.1", 1)})


def test_only_the_header_that_vercel_sets_names_the_client() -> None:
    forged = (b"x-forwarded-for", b"1.2.3.4")

    assert client_address(request([forged])) == "10.0.0.1"
    vercel = (b"x-vercel-forwarded-for", b"203.0.113.7")
    assert client_address(request([forged, vercel])) == "203.0.113.7"
