"""Shared API dependencies: the signed-in user (ADR-006)."""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.auth import (
    AuthNotConfiguredError,
    AuthUnavailableError,
    InvalidTokenError,
    get_verifier,
)
from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.services.users import CurrentUser, UserService

_bearer = HTTPBearer(auto_error=False, description="Neon Auth JWT")
_UNAUTHORIZED = {"WWW-Authenticate": 'Bearer realm="dbx"'}


def client_address(request: Request) -> str:
    """The client's IP address, for rate limits only: never store or log it.

    Vercel sets `x-vercel-forwarded-for` itself and drops what a client sends under that name.
    Without Vercel in front (local development, tests) it is the peer's address.
    """
    peer = request.client.host if request.client else ""
    return request.headers.get("x-vercel-forwarded-for", peer)


async def current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> CurrentUser:
    """The user behind a verified bearer token; 401/429/503 otherwise."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise ProblemError(401, detail="Sign in first.", headers=_UNAUTHORIZED)
    try:
        verifier = get_verifier(
            settings.auth_jwks_url, settings.auth_issuer, settings.auth_audience
        )
        claims = await verifier.verify(credentials.credentials)
    except AuthNotConfiguredError as exc:
        raise ProblemError(503, detail="Authentication is not configured.") from exc
    except AuthUnavailableError as exc:
        raise ProblemError(503, detail="Sign-in is unavailable. Try again shortly.") from exc
    except InvalidTokenError as exc:
        raise ProblemError(
            401, detail="Session expired or invalid.", headers=_UNAUTHORIZED
        ) from exc
    return await UserService(session).current_user(claims, client_address(request))


CurrentUserDep = Annotated[CurrentUser, Depends(current_user)]
