"""Who may use the API: the allowlist and the users row (ADR-006)."""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.auth import Claims
from dbx.core.problems import ProblemError
from dbx.repositories.users import UserRepository


@dataclass(frozen=True, slots=True)
class CurrentUser:
    id: str
    email: str


class UserService:
    def __init__(self, session: AsyncSession, allowed_emails: frozenset[str]) -> None:
        self._session = session
        self._allowed = allowed_emails

    async def current_user(self, claims: Claims) -> CurrentUser:
        """Check the allowlist and verified email, then create the users row once."""
        email = claims.email.strip().lower()
        if email not in self._allowed:
            # Sign-up is closed (R2 has no spending cap): no row for strangers.
            raise ProblemError(403, detail="This account is not invited.")
        if not claims.email_verified:
            raise ProblemError(403, detail="Verify your email address first.")
        user = await UserRepository(self._session).get_or_create(claims.sub, email)
        await self._session.commit()
        return CurrentUser(id=user.id, email=user.email)
