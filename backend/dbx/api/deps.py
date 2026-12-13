"""Shared API dependencies: the signed-in user (ADR-006)."""

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.auth import AuthNotConfiguredError, InvalidTokenError, get_verifier
from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.services.users import CurrentUser, UserService

_bearer = HTTPBearer(auto_error=False, description="Neon Auth JWT")
_UNAUTHORIZED = {"WWW-Authenticate": 'Bearer realm="dbx"'}


async def current_user(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """The verified, allowlisted user behind the bearer token; 401/403/503 otherwise."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ProblemError(401, detail="Sign in first.", headers=_UNAUTHORIZED)
    try:
        verifier = get_verifier(
            settings.auth_jwks_url, settings.auth_issuer, settings.auth_audience
        )
        claims = await verifier.verify(credentials.credentials)
    except AuthNotConfiguredError as exc:
        raise ProblemError(503, detail="Authentication is not configured.") from exc
    except InvalidTokenError as exc:
        raise ProblemError(
            401, detail="Session expired or invalid.", headers=_UNAUTHORIZED
        ) from exc
    return await UserService(session, settings.allowed_email_set).current_user(claims)


CurrentUserDep = Annotated[CurrentUser, Depends(current_user)]
