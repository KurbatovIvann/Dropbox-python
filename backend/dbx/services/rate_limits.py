"""Rate limits (ADR-011): counters in Postgres, per account or per hashed IP address.

A window is fixed: it begins on the hour or at midnight UTC. A use is counted in the caller's
transaction: when that rolls back, because the limit is reached or for any other reason, the use
does not count.
"""

import hashlib
import hmac
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.problems import ProblemError
from dbx.repositories.rates import RateRepository

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
KEEP_COUNTERS_FOR = timedelta(days=2)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# One IPv6 customer gets at least a /64, so the addresses inside it are one visitor.
_IPV6_PREFIX = 64


@dataclass(frozen=True, slots=True)
class Limit:
    name: str
    count: int
    window: timedelta
    detail: str


UPLOAD_STARTS = Limit(
    "upload", 60, HOUR, "You can start 60 uploads an hour. Try again a little later."
)
FILE_OPENS = Limit(  # downloads and previews together
    "file-open", 600, HOUR, "You can open 600 files an hour. Try again a little later."
)
ACCOUNTS_PER_IP = Limit(
    "account-ip", 20, DAY, "Too many new accounts from your network today. Try again tomorrow."
)
ACCOUNTS = Limit(
    "account", 200, DAY, "Too many people signed up today. Your account will work tomorrow."
)
NEW_LINKS = Limit("link", 20, DAY, "You can create 20 links a day. Try again tomorrow.")
LINK_VIEWS = Limit("link-view-ip", 600, HOUR, "Too many requests. Try again a little later.")
LINK_DOWNLOADS = Limit(
    "link-download-ip", 60, HOUR, "Too many downloads from your network. Try again a little later."
)
LINK_PREVIEWS = Limit("link-preview-ip", 120, HOUR, "Too many requests. Try again a little later.")
LINK_REPORTS = Limit("link-report-ip", 20, DAY, "Too many reports. Try again tomorrow.")


def _now() -> datetime:
    return datetime.now(UTC)


class RateLimiter:
    def __init__(self, session: AsyncSession, clock: Callable[[], datetime] = _now) -> None:
        self._repo = RateRepository(session)
        self._clock = clock

    async def use(self, limit: Limit, subject: str = "") -> None:
        """Count one use by `subject`; 429 with `Retry-After` when that is over the limit."""
        now = self._clock()
        start = _window_start(now, limit.window)
        if await self._repo.add(f"{limit.name}:{subject}", start) > limit.count:
            wait = int((start + limit.window - now).total_seconds()) + 1
            raise ProblemError(429, detail=limit.detail, headers={"Retry-After": str(wait)})

    async def use_by_ip(self, limit: Limit, address: str) -> None:
        """The same per IP address, which is stored only as a hash with today's salt."""
        await self.use(limit, await self.hash_address(address))

    async def hash_address(self, address: str) -> str:
        """What stands for an IP address wherever one would be stored; it changes every day."""
        salt = await self._repo.salt(self._clock().date())
        return hmac.new(salt, _network(address).encode(), hashlib.sha256).hexdigest()

    async def first_in(self, name: str, window: timedelta) -> bool:
        """Count one use of `name`; True for the first one in this window. A parallel caller
        waits for the first one's transaction and then gets False."""
        return await self._repo.add(name, _window_start(self._clock(), window)) == 1

    async def forget_old(self) -> None:
        """Delete counters, and salts with them, older than two days."""
        await self._repo.delete_before(self._clock() - KEEP_COUNTERS_FOR)


def _window_start(now: datetime, window: timedelta) -> datetime:
    return now - (now - _EPOCH) % window


def _network(address: str) -> str:
    """The address, or its /64 for IPv6; whatever is not an address is one shared visitor."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(ip), _IPV6_PREFIX), strict=False))
    return str(ip)
