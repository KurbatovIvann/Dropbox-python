"""The users row behind a sign-in, and the limits on new ones (ADR-006, ADR-011)."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.auth import Claims
from dbx.core.db import get_session
from dbx.core.errors import NotFoundError, RateLimitedError
from dbx.repositories.users import UserRepository
from dbx.services.rate_limits import ACCOUNTS, ACCOUNTS_PER_IP, RateLimiter


@dataclass(frozen=True, slots=True)
class CurrentUser:
    id: str
    email: str


@dataclass(frozen=True, slots=True)
class Account:
    id: str
    email: str
    email_verified: bool
    quota_bytes: int
    used_bytes: int
    reserved_bytes: int


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_user(self, claims: Claims, address: str = "") -> CurrentUser:
        """Create the users row once. Anybody may sign up, with or without a verified email.

        A row belongs to a Neon Auth id. Never look one up by email: an unverified email proves
        nothing about who typed it. `address` is the client's IP address, for the limits on
        new accounts.
        """
        email = claims.email.strip().lower()
        users = UserRepository(self._session)
        user = await users.get(claims.sub)
        if user is None:
            if await users.create(claims.sub, email, email_verified=claims.email_verified):
                # Counted with the row it is for: over the limit, neither is kept.
                limiter = RateLimiter(self._session)
                try:
                    await limiter.use_by_ip(ACCOUNTS_PER_IP, address)
                    await limiter.use(ACCOUNTS)
                except RateLimitedError:
                    await self._session.rollback()
                    raise
        elif user.email_verified != claims.email_verified:
            user.email_verified = claims.email_verified
        await self._session.commit()
        return CurrentUser(id=claims.sub, email=user.email if user else email)


class AccountService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: str) -> Account:
        user = await UserRepository(self._session).get(user_id)
        if user is None:  # current_user creates the row first
            raise NotFoundError("User not found.")
        return Account(
            id=user.id,
            email=user.email,
            email_verified=user.email_verified,
            quota_bytes=user.quota_bytes,
            used_bytes=user.used_bytes,
            reserved_bytes=user.reserved_bytes,
        )


def get_account_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AccountService:
    return AccountService(session)
