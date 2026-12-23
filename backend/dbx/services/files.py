"""The signed-in user's files: the list (spec "List"), delete (DRO-61), download (DRO-80)."""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError
from dbx.repositories.users import UserRepository
from dbx.services.rate_limits import FILE_OPENS, RateLimiter

log = logging.getLogger("dbx.services.files")

# The only types a browser may show from our storage, by extension. SVG and HTML can carry
# scripts and are left out on purpose. The web keeps the same list in `lib/file-kind.ts`.
_PREVIEW_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
    "pdf": "application/pdf",
}


def preview_type(name: str, content_type: str | None) -> str | None:
    """The type to show a file as, or None when it is not shown.

    The extension decides. The type sent with the upload counts only for a name without one,
    and only as a choice from the same list. A file that lies about itself is still answered
    with a listed type, so the browser shows a broken picture and runs nothing.
    """
    _, dot, extension = name.rpartition(".")
    if dot:
        return _PREVIEW_TYPES.get(extension.lower())
    return content_type if content_type in _PREVIEW_TYPES.values() else None


@dataclass(frozen=True, slots=True)
class FileInfo:
    id: uuid.UUID
    name: str
    size: int
    content_type: str | None
    created_at: datetime
    parent_id: uuid.UUID | None  # null = the root

    @classmethod
    def of(cls, node: Node) -> "FileInfo":
        return cls(
            node.id, node.name, node.size, node.content_type, node.created_at, node.parent_id
        )


@dataclass(frozen=True, slots=True)
class FileLink:
    url: str
    expires_at: datetime


FILE_URL_TTL = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(UTC)


class FileService:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session = session
        self._storage = storage
        self._clock = clock

    async def list_files(self, owner_id: str) -> list[FileInfo]:
        """The owner's ready, non-deleted files, newest first."""
        nodes = await NodeRepository(self._session).list_ready_files(owner_id)
        return [FileInfo.of(node) for node in nodes]

    async def download(self, owner_id: str, file_id: uuid.UUID) -> FileLink:
        """A presigned GET for one of the owner's ready files, valid for 5 minutes (DRO-80).

        Same access rule as `delete`: 404 for another user's id, an unknown, deleted or trashed
        id, a pending upload or a folder, with one detail so nothing hints that the file exists.
        429 after `FILE_OPENS` in an hour; a refused request does not count.
        Only signs (local, no I/O): the bytes go from storage to the browser (ADR-004).
        """
        storage, key, node = await self._stored(owner_id, file_id)
        await self._count_open(owner_id)
        get = storage.presign_get(
            key, filename=node.name, expires_in=FILE_URL_TTL, now=self._clock()
        )
        return FileLink(get.url, get.expires_at)

    async def preview(self, owner_id: str, file_id: uuid.UUID) -> FileLink:
        """A link that shows the owner's ready file in the browser.

        404 for the same files as `download`, 415 for a kind that is not shown, and 429 from the
        same count.
        """
        storage, key, node = await self._stored(owner_id, file_id)
        content_type = preview_type(node.name, node.content_type)
        if content_type is None:
            raise ProblemError(415, detail="This kind of file has no preview.")
        await self._count_open(owner_id)
        get = storage.presign_inline(
            key,
            name=node.name,
            content_type=content_type,
            expires_in=FILE_URL_TTL,
            now=self._clock(),
        )
        return FileLink(get.url, get.expires_at)

    async def _stored(self, owner_id: str, file_id: uuid.UUID) -> tuple[ObjectStorage, str, Node]:
        """The owner's ready file and where its bytes are, or 404 as in `download`."""
        if self._storage is None:
            raise ProblemError(503, detail="File storage is unavailable.")
        node = await NodeRepository(self._session).get_owned(file_id, owner_id)
        if (
            node is None
            or node.kind != NodeKind.FILE
            or node.status != NodeStatus.READY
            or node.storage_key is None
        ):
            raise ProblemError(404, detail="File not found.")
        return self._storage, node.storage_key, node

    async def _count_open(self, owner_id: str) -> None:
        await RateLimiter(self._session, self._clock).use(FILE_OPENS, owner_id)
        await self._session.commit()

    async def delete(self, owner_id: str, file_id: uuid.UUID) -> None:
        """Hide the owner's ready file and stop counting it, then delete its object.

        404 for anything that is not one of the owner's visible `ready` files: another user's
        id, an unknown id, a deleted file (so a repeated delete is 404) and a `pending` upload.
        A pending upload's reservation belongs to `complete` and the stale-upload sweep
        (DRO-38), so delete never touches `reserved_bytes`.

        The node and `used_bytes` change in one transaction, under the user row lock (the same
        lock order as `complete`: user, then node). The object is deleted after the commit, so
        no transaction stays open across a storage call. If that DELETE fails the file is
        already gone for the user and its bytes are no longer counted; the object is left
        orphaned in the bucket and logged (accepted for now, see DRO-61).
        """
        if self._storage is None:
            raise ProblemError(503, detail="File storage is unavailable.")
        user = await UserRepository(self._session).get_for_update(owner_id)
        node = await NodeRepository(self._session).get_owned(file_id, owner_id, for_update=True)
        if (
            user is None
            or node is None
            or node.kind != NodeKind.FILE
            or node.status != NodeStatus.READY
            or node.storage_key is None
        ):
            await self._session.commit()  # ends the transaction and its locks
            raise ProblemError(404, detail="File not found.")
        key = node.storage_key
        node.deleted_at = self._clock()
        # Never below zero: the CHECK constraint would reject it and fail the delete.
        user.used_bytes = max(0, user.used_bytes - node.size)
        await self._session.commit()
        try:
            await self._storage.delete(key)
        except StorageError as exc:
            log.warning("file %s deleted but its object was not: %s", file_id, exc)


def get_file_service(session: Annotated[AsyncSession, Depends(get_session)]) -> FileService:
    """For reads: no storage needed, so the list works even when storage is not configured."""
    return FileService(session)


def get_file_service_with_storage(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> FileService:
    """For delete, download and preview: storage is configured or the request is 503."""
    try:
        storage = S3Storage.from_settings(settings)
    except StorageError as exc:
        raise ProblemError(503, detail="File storage is unavailable.") from exc
    return FileService(session, storage)
