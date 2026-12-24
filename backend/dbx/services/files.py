"""The signed-in user's files: download, preview and delete (DRO-61, DRO-80, DRO-106)."""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.clock import Clock, utc_now
from dbx.core.errors import NoPreviewError, NotFoundError
from dbx.repositories.models import Node, NodeKind, NodeStatus
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, StorageError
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


class FileService:
    """What needs the stored object; `FolderService` lists files."""

    def __init__(
        self, session: AsyncSession, storage: ObjectStorage, clock: Clock = utc_now
    ) -> None:
        self._session = session
        self._storage = storage
        self._clock = clock

    async def download(self, owner_id: str, file_id: uuid.UUID) -> FileLink:
        """A presigned GET for one of the owner's ready files, valid for 5 minutes (DRO-80).

        Same access rule as `delete`: `NotFoundError` for another user's id, an unknown, deleted or
        trashed id, a pending upload or a folder, with one detail so nothing hints that the file
        exists.
        Limited to `FILE_OPENS`; a refused request does not count.
        Only signs (local, no I/O): the bytes go from storage to the browser (ADR-004).
        """
        key, node = await self._stored(owner_id, file_id)
        await self._count_open(owner_id)
        get = self._storage.presign_get(
            key, filename=node.name, expires_in=FILE_URL_TTL, now=self._clock()
        )
        return FileLink(get.url, get.expires_at)

    async def preview(self, owner_id: str, file_id: uuid.UUID) -> FileLink:
        """A link that shows the owner's ready file in the browser.

        The same rule and the same limit as `download`.
        """
        key, node = await self._stored(owner_id, file_id)
        content_type = preview_type(node.name, node.content_type)
        if content_type is None:
            raise NoPreviewError("This kind of file has no preview.")
        await self._count_open(owner_id)
        get = self._storage.presign_inline(
            key,
            name=node.name,
            content_type=content_type,
            expires_in=FILE_URL_TTL,
            now=self._clock(),
        )
        return FileLink(get.url, get.expires_at)

    async def _stored(self, owner_id: str, file_id: uuid.UUID) -> tuple[str, Node]:
        """The object key and the row of the owner's ready file; else `NotFoundError`."""
        node = await NodeRepository(self._session).get_owned(file_id, owner_id)
        if (
            node is None
            or node.kind != NodeKind.FILE
            or node.status != NodeStatus.READY
            or node.storage_key is None
        ):
            raise NotFoundError("File not found.")
        return node.storage_key, node

    async def _count_open(self, owner_id: str) -> None:
        await RateLimiter(self._session, self._clock).use(FILE_OPENS, owner_id)
        await self._session.commit()

    async def delete(self, owner_id: str, file_id: uuid.UUID) -> None:
        """Hide the owner's ready file and stop counting it, then delete its object.

        `NotFoundError` for anything that is not one of the owner's visible `ready` files: another
        user's id, an unknown id, a deleted file (so a repeated delete fails) and a `pending`
        upload. Its reservation belongs to `complete` and the stale-upload sweep
        (DRO-38), so delete never touches `reserved_bytes`.

        The node and `used_bytes` change in one transaction, under the user row lock (the same
        lock order as `complete`: user, then node). The object is deleted after the commit, so
        no transaction stays open across a storage call. If that DELETE fails the file is
        already gone for the user and its bytes are no longer counted; the upload sweep deletes
        the object later.
        """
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
            raise NotFoundError("File not found.")
        key = node.storage_key
        node.deleted_at = self._clock()
        # Never below zero: the CHECK constraint would reject it and fail the delete.
        user.used_bytes = max(0, user.used_bytes - node.size)
        await self._session.commit()
        try:
            await self._storage.delete(key)
        except StorageError as exc:
            log.warning("file %s deleted but its object was not: %s", file_id, exc)
