"""Data access for `users`."""

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.repositories.models import User

# Key of the transaction-level advisory lock that guards the global storage cap.
_QUOTA_LOCK = 0x0DB0_0001


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: str) -> User | None:
        return await self._session.get(User, user_id)

    async def create(self, user_id: str, email: str, *, email_verified: bool = False) -> bool:
        """Insert the user; False when a concurrent first request has done it already."""
        created = await self._session.scalar(
            insert(User)
            .values(id=user_id, email=email, email_verified=email_verified)
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(User.id)
        )
        return created is not None

    async def get_for_update(self, user_id: str) -> User | None:
        """The user row, locked until the transaction ends (quota changes go through it)."""
        return await self._session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def lock_global_quota(self) -> None:
        """Serialise reservations across users until the transaction ends, so the global
        cap cannot be overshot by two users reserving at once."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": _QUOTA_LOCK}
        )

    async def total_bytes(self) -> int:
        """Used plus reserved bytes over all users."""
        total = await self._session.scalar(
            select(func.coalesce(func.sum(User.used_bytes + User.reserved_bytes), 0))
        )
        return int(total or 0)

    async def unverified_bytes(self) -> int:
        """Used plus reserved bytes over the users whose email is not verified."""
        total = await self._session.scalar(
            select(func.coalesce(func.sum(User.used_bytes + User.reserved_bytes), 0)).where(
                User.email_verified.is_(False)
            )
        )
        return int(total or 0)
