"""Data access for `rate_counters` and `rate_salts` (ADR-011)."""

import secrets
from datetime import date, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import RateCounter, RateSalt


class RateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, key: str, window_start: datetime) -> int:
        """Count one use of `key` and return the new count. One statement, and the row stays
        locked until the transaction ends, so parallel requests cannot slip past a limit."""
        insertion = insert(RateCounter).values(key=key, window_start=window_start, count=1)
        count = await self._session.scalar(
            insertion.on_conflict_do_update(
                index_elements=[RateCounter.key, RateCounter.window_start],
                set_={"count": RateCounter.count + 1},
            ).returning(RateCounter.count)
        )
        return int(count or 0)

    async def salt(self, day: date) -> bytes:
        """That day's random salt, made on first use."""
        query = select(RateSalt.salt).where(RateSalt.day == day)
        salt = await self._session.scalar(query)
        if salt is None:
            await self._session.execute(
                insert(RateSalt)
                .values(day=day, salt=secrets.token_bytes(32))
                .on_conflict_do_nothing(index_elements=[RateSalt.day])
            )
            salt = (await self._session.scalars(query)).one()  # ours, or a parallel request's
        return salt

    async def delete_before(self, at: datetime) -> None:
        await self._session.execute(delete(RateCounter).where(RateCounter.window_start < at))
        await self._session.execute(delete(RateSalt).where(RateSalt.day < at.date()))
