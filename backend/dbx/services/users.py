"""Who may use the API: the allowlist, the users row (ADR-006), limits on new ones (ADR-011)."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.auth import Claims
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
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
    def __init__(self, session: AsyncSession, allowed_emails: frozenset[str]) -> None:
        self._session = session
        self._allowed = allowed_emails

    async def current_user(self, claims: Claims, address: str = "") -> CurrentUser:
        """Check the allowlist and verified email, then create the users row once.

        `address` is the client's IP address, for the limits on new accounts.
        """
        email = claims.email.strip().lower()
        if email not in self._allowed:
            # Sign-up is closed (R2 has no spending cap): no row for strangers.
            raise ProblemError(403, detail="This account is not invited.")
        if not claims.email_verified:
            raise ProblemError(403, detail="Verify your email address first.")
        users = UserRepository(self._session)
        user = await users.get(claims.sub)
        if user is None:
            if await users.create(claims.sub, email, email_verified=claims.email_verified):
                # Counted with the row it is for: over the limit, neither is kept.
                limiter = RateLimiter(self._session)
                try:
                    await limiter.use_by_ip(ACCOUNTS_PER_IP, address)
                    await limiter.use(ACCOUNTS)
                except ProblemError:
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
            raise ProblemError(404, detail="User not found.")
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
