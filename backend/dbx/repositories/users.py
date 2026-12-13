"""Data access for `users`."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: str) -> User | None:
        return await self._session.get(User, user_id)

    async def get_or_create(self, user_id: str, email: str) -> User:
        """Insert the user if missing; safe under concurrent first requests."""
        await self._session.execute(
            insert(User)
            .values(id=user_id, email=email)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        # Just inserted or already present: exactly one row.
        return (await self._session.scalars(select(User).where(User.id == user_id))).one()
