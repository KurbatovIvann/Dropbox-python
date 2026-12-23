"""Public links to files: what their owner does with them, and what a visitor sees (ADR-011).

A visitor gets the same 404 for a link that is unknown, expired, turned off, paused or used up,
and for a file that is in trash or deleted, so the answer never says which it is. Tokens are
never logged.
"""

import re
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.repositories.links import LinkRepository
from dbx.repositories.models import Node, NodeKind, NodeStatus, ShareLink
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError
from dbx.repositories.users import UserRepository
from dbx.services.files import FILE_URL_TTL, FileLink, preview_type
from dbx.services.rate_limits import (
    LINK_DOWNLOADS,
    LINK_PREVIEWS,
    LINK_REPORTS,
    LINK_VIEWS,
    NEW_LINKS,
    RateLimiter,
)

TOKEN_BYTES = 24  # 192 random bits, 32 characters
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_ACTIVE_LINKS = 50  # per account
MAX_DOWNLOADS = 100  # per link: a link is not a hosting service
MAX_PICTURE_BYTES = 20 * 1024 * 1024  # shown on the link's page; a larger one is only downloaded
REPORTS_TO_PAUSE = 3  # from different IP addresses
EMAIL_NOT_VERIFIED = "email_not_verified"  # the interface asks for the code when it sees this

DEAD_LINK = "This link no longer works."

Reason = Literal["malware", "phishing", "illegal", "other"]


@dataclass(frozen=True, slots=True)
class LinkInfo:
    id: uuid.UUID
    token: str
    node_id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime
    expires_at: datetime
    download_count: int
    paused: bool

    @classmethod
    def of(cls, link: ShareLink, node: Node) -> "LinkInfo":
        return cls(
            id=link.id,
            token=link.token,
            node_id=node.id,
            name=node.name,
            size=node.size,
            content_type=node.content_type,
            created_at=link.created_at,
            expires_at=link.expires_at,
            download_count=link.download_count,
            paused=link.paused_at is not None,
        )


@dataclass(frozen=True, slots=True)
class SharedFile:
    """What a visitor may know: never the owner."""

    name: str
    size: int
    content_type: str | None
    expires_at: datetime


def _now() -> datetime:
    return datetime.now(UTC)


class LinkService:
    """The owner's side."""

    def __init__(self, session: AsyncSession, clock: Callable[[], datetime] = _now) -> None:
        self._session = session
        self._links = LinkRepository(session)
        self._clock = clock

    async def create(self, owner_id: str, node_id: uuid.UUID, days: int) -> LinkInfo:
        """A new link to the owner's file. It takes a verified email, so that strangers cannot
        publish files under an address that is not theirs."""
        user = await UserRepository(self._session).get_for_update(owner_id)
        node = await NodeRepository(self._session).get_owned(node_id, owner_id)
        if user is None or node is None or node.status != NodeStatus.READY:
            raise ProblemError(404, detail="File not found.")
        if node.kind != NodeKind.FILE:
            raise ProblemError(422, detail="Only files can be shared, not folders.")
        if not user.email_verified:
            raise ProblemError(
                403,
                title="Verify your email to share",
                detail="Confirm your email address to create public links.",
                code=EMAIL_NOT_VERIFIED,
            )
        if await self._links.has_paused(node.id):
            raise ProblemError(
                409,
                title="Reported file",
                detail="A link to this file was paused after reports, so it cannot be shared.",
            )
        now = self._clock()
        # Counted under the user row lock, so two requests at once cannot pass the limit.
        if len(await self._links.list_active(owner_id, now)) >= MAX_ACTIVE_LINKS:
            raise ProblemError(
                409,
                title="Too many links",
                detail=f"You can have {MAX_ACTIVE_LINKS} active links. Turn one off first.",
            )
        await RateLimiter(self._session, self._clock).use(NEW_LINKS, owner_id)
        link = await self._links.add(
            ShareLink(
                id=uuid.uuid4(),
                node_id=node.id,
                token=secrets.token_urlsafe(TOKEN_BYTES),
                expires_at=now + timedelta(days=days),
            )
        )
        info = LinkInfo.of(link, node)
        await self._session.commit()
        return info

    async def list_active(self, owner_id: str) -> list[LinkInfo]:
        rows = await self._links.list_active(owner_id, self._clock())
        return [LinkInfo.of(link, node) for link, node in rows]

    async def turn_off(self, owner_id: str, link_id: uuid.UUID) -> None:
        now = self._clock()
        link = await self._links.get_owned(link_id, owner_id, now)
        if link is None:
            raise ProblemError(404, detail="Link not found.")
        link.revoked_at = now
        await self._session.commit()


class PublicLinkService:
    """The visitor's side: no sign-in, limited by IP address."""

    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session = session
        self._storage = storage
        self._links = LinkRepository(session)
        self._limiter = RateLimiter(session, clock)
        self._clock = clock

    async def open(self, token: str, address: str) -> SharedFile:
        await self._limiter.use_by_ip(LINK_VIEWS, address)
        await self._session.commit()  # a miss counts too
        link, node = await self._find(token)
        return SharedFile(node.name, node.size, node.content_type, link.expires_at)

    async def download(self, token: str, address: str) -> FileLink:
        """Count one download and sign it. A signed URL counts, used or not: storage does not
        tell us, and the URL works for anybody until it expires."""
        if self._storage is None:
            raise ProblemError(503, detail="File storage is unavailable.")
        await self._limiter.use_by_ip(LINK_DOWNLOADS, address)
        await self._session.commit()
        # Under the row lock, so downloads at once cannot pass the limit of the link.
        link, node = await self._find(token, for_update=True)
        if node.storage_key is None:
            raise ProblemError(404, detail=DEAD_LINK)
        get = self._storage.presign_get(
            node.storage_key, filename=node.name, expires_in=FILE_URL_TTL, now=self._clock()
        )
        link.download_count += 1
        await self._session.commit()
        return FileLink(get.url, get.expires_at)

    async def preview(self, token: str, address: str) -> FileLink:
        """Sign the shared picture for the link's own page. It is not a download, so it does not
        count as one; the limits per address and per size keep it from replacing downloads."""
        if self._storage is None:
            raise ProblemError(503, detail="File storage is unavailable.")
        await self._limiter.use_by_ip(LINK_PREVIEWS, address)
        await self._session.commit()
        _, node = await self._find(token)
        if node.storage_key is None:
            raise ProblemError(404, detail=DEAD_LINK)
        content_type = preview_type(node.name, node.content_type)
        if (
            content_type is None
            or not content_type.startswith("image/")
            or node.size > MAX_PICTURE_BYTES
        ):
            raise ProblemError(415, detail="This file has no preview.")
        get = self._storage.presign_inline(
            node.storage_key,
            name=node.name,
            content_type=content_type,
            expires_in=FILE_URL_TTL,
            now=self._clock(),
        )
        return FileLink(get.url, get.expires_at)

    async def report(self, token: str, address: str, reason: Reason) -> None:
        """Note the report; the link stops working once enough visitors have reported it.

        The reporter's hash changes with the daily salt, so one address counts once a day.
        """
        await self._limiter.use_by_ip(LINK_REPORTS, address)
        await self._session.commit()
        link, _ = await self._find(token, for_update=True)
        reporter = await self._limiter.hash_address(address)
        if await self._links.report(link.id, reporter, reason) >= REPORTS_TO_PAUSE:
            link.paused_at = self._clock()
        await self._session.commit()

    async def _find(self, token: str, *, for_update: bool = False) -> tuple[ShareLink, Node]:
        found = None
        if _TOKEN.fullmatch(token):  # else it is not ours, and may not even be valid text
            found = await self._links.find(
                token, self._clock(), max_downloads=MAX_DOWNLOADS, for_update=for_update
            )
        if found is None:
            raise ProblemError(404, detail=DEAD_LINK)
        return found


def get_link_service(session: Annotated[AsyncSession, Depends(get_session)]) -> LinkService:
    return LinkService(session)


def get_public_link_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PublicLinkService:
    return PublicLinkService(session)


def get_public_link_service_with_storage(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PublicLinkService:
    """For downloads and previews: storage is configured or the request is 503."""
    try:
        storage = S3Storage.from_settings(settings)
    except StorageError as exc:
        raise ProblemError(503, detail="File storage is unavailable.") from exc
    return PublicLinkService(session, storage)
