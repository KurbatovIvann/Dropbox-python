"""What the routes depend on: settings, session, storage and clock, the signed-in user (ADR-006),
and the services built from them. Nothing below the API knows about FastAPI.

Tests replace `get_settings`, `get_session`, `get_storage`, `get_clock` and `current_user`.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.api.problems import ProblemError
from dbx.core.auth import (
    AuthNotConfiguredError,
    AuthUnavailableError,
    InvalidTokenError,
    get_verifier,
)
from dbx.core.clock import Clock, utc_now
from dbx.core.config import Settings, get_settings
from dbx.core.db import new_session
from dbx.services.cleanup import RequestCleanup
from dbx.services.files import FileService
from dbx.services.folders import FolderService
from dbx.services.health import HealthService, build_health_service
from dbx.services.links import LinkService, PublicLinkService, SharedFileService
from dbx.services.organise import OrganiseService
from dbx.services.search import SearchService
from dbx.services.storage import ObjectStorage, open_storage
from dbx.services.trash import TrashService
from dbx.services.trash_purge import TrashPurger
from dbx.services.uploads import UploadService
from dbx.services.users import AccountService, CurrentUser, UserService

_bearer = HTTPBearer(auto_error=False, description="Neon Auth JWT")
_UNAUTHORIZED = {"WWW-Authenticate": 'Bearer realm="dbx"'}

SettingsDep = Annotated[Settings, Depends(get_settings)]


async def get_session(settings: SettingsDep) -> AsyncIterator[AsyncSession]:
    """One session per request; the service commits."""
    async with new_session(settings) as session:
        yield session


def get_storage(settings: SettingsDep) -> ObjectStorage:
    """For the routes that cannot do without storage: 503 when it is not configured."""
    return open_storage(settings)


def get_clock() -> Clock:
    return utc_now


SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[ObjectStorage, Depends(get_storage)]
ClockDep = Annotated[Clock, Depends(get_clock)]


def client_address(request: Request) -> str:
    """The client's IP address, for rate limits only: never store or log it.

    Vercel sets `x-vercel-forwarded-for` itself and drops what a client sends under that name.
    Without Vercel in front (local development, tests) it is the peer's address.
    """
    peer = request.client.host if request.client else ""
    return request.headers.get("x-vercel-forwarded-for", peer)


AddressDep = Annotated[str, Depends(client_address)]


async def current_user(
    address: AddressDep,
    settings: SettingsDep,
    session: SessionDep,
    clock: ClockDep,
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
    return await UserService(session, clock).current_user(claims, address)


CurrentUserDep = Annotated[CurrentUser, Depends(current_user)]


def get_account_service(session: SessionDep) -> AccountService:
    return AccountService(session)


def get_file_service(session: SessionDep, storage: StorageDep, clock: ClockDep) -> FileService:
    return FileService(session, storage, clock)


def get_folder_service(session: SessionDep) -> FolderService:
    return FolderService(session)


def get_link_service(session: SessionDep, clock: ClockDep) -> LinkService:
    return LinkService(session, clock)


def get_organise_service(session: SessionDep) -> OrganiseService:
    return OrganiseService(session)


def get_public_link_service(session: SessionDep, clock: ClockDep) -> PublicLinkService:
    return PublicLinkService(session, clock)


def get_search_service(session: SessionDep) -> SearchService:
    return SearchService(session)


def get_shared_file_service(
    session: SessionDep, storage: StorageDep, clock: ClockDep
) -> SharedFileService:
    return SharedFileService(session, storage, clock)


def get_trash_service(session: SessionDep, clock: ClockDep) -> TrashService:
    return TrashService(session, clock)


def get_upload_service(session: SessionDep, storage: StorageDep, clock: ClockDep) -> UploadService:
    return UploadService(session, storage, clock)


def get_trash_purger(session: SessionDep, storage: StorageDep, clock: ClockDep) -> TrashPurger:
    return TrashPurger(session, storage, clock)


def get_health_service(settings: SettingsDep) -> HealthService:
    return build_health_service(settings)


def get_request_cleanup(settings: SettingsDep, clock: ClockDep) -> RequestCleanup:
    return RequestCleanup(settings, clock)


AccountServiceDep = Annotated[AccountService, Depends(get_account_service)]
FileServiceDep = Annotated[FileService, Depends(get_file_service)]
FolderServiceDep = Annotated[FolderService, Depends(get_folder_service)]
HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]
LinkServiceDep = Annotated[LinkService, Depends(get_link_service)]
OrganiseServiceDep = Annotated[OrganiseService, Depends(get_organise_service)]
PublicLinkServiceDep = Annotated[PublicLinkService, Depends(get_public_link_service)]
RequestCleanupDep = Annotated[RequestCleanup, Depends(get_request_cleanup)]
SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
SharedFileServiceDep = Annotated[SharedFileService, Depends(get_shared_file_service)]
TrashPurgerDep = Annotated[TrashPurger, Depends(get_trash_purger)]
TrashServiceDep = Annotated[TrashService, Depends(get_trash_service)]
UploadServiceDep = Annotated[UploadService, Depends(get_upload_service)]
