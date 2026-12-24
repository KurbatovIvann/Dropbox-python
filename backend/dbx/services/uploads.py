"""Presigned uploads (spec "Upload", ADR-004): reserve quota, sign the exact size, complete.

Quota counters change in the same transaction as the node, under a lock on the user row
(`SELECT ... FOR UPDATE`). Reservations also take a transaction-level advisory lock, so the
global cap holds when two users reserve at once.
"""

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from dbx.core.config import Settings, get_settings
from dbx.core.db import get_session
from dbx.core.problems import ProblemError
from dbx.repositories.models import Node, NodeKind, NodeStatus, User
from dbx.repositories.nodes import NodeRepository
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError, object_key
from dbx.repositories.users import UserRepository
from dbx.services.files import FileInfo
from dbx.services.nodes import check_place, validate_name
from dbx.services.rate_limits import UPLOAD_STARTS, RateLimiter

MAX_FILE_BYTES = 100 * 1024**2  # per file; bigger files need multipart (out of scope)
GLOBAL_CAP_BYTES = 8 * 1024**3  # all users together, below the R2 free tier
UNVERIFIED_CAP_BYTES = 2 * 1024**3  # all users with an unverified email together (ADR-011)
UPLOAD_URL_TTL = timedelta(minutes=15)
# Margin for clock skew between the app, the database (node.created_at) and storage.
UPLOAD_URL_GRACE = timedelta(seconds=60)
MAX_CONTENT_TYPE_CHARS = 255
DEFAULT_CONTENT_TYPE = "application/octet-stream"
_MIME_PART = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
# `type/subtype`, optionally followed by parameters in printable ASCII.
_CONTENT_TYPE = re.compile(rf"{_MIME_PART}/{_MIME_PART}(;[\x20-\x7e]*)?")


@dataclass(frozen=True, slots=True)
class UploadTicket:
    file_id: uuid.UUID
    upload_url: str
    headers: dict[str, str]
    expires_at: datetime


def normalize_content_type(content_type: str) -> str:
    """A MIME type; empty (what browsers send for unknown types) means binary."""
    content_type = content_type.strip()
    if not content_type:
        return DEFAULT_CONTENT_TYPE
    if len(content_type) > MAX_CONTENT_TYPE_CHARS or not _CONTENT_TYPE.fullmatch(content_type):
        raise ProblemError(422, detail="The content type is not a valid MIME type.")
    return content_type


def check_size(size: int) -> None:
    if size > MAX_FILE_BYTES:
        raise ProblemError(413, detail=f"A file can be at most {MAX_FILE_BYTES} bytes.")


def check_quota(user: User, size: int, global_total: int) -> None:
    """507 when the user's or the global used + reserved + size would exceed its cap."""
    if user.used_bytes + user.reserved_bytes + size > user.quota_bytes:
        raise ProblemError(507, detail="Your storage quota is full.")
    if global_total + size > GLOBAL_CAP_BYTES:
        raise ProblemError(507, detail="The service is out of storage space.")


def check_unverified_pool(size: int, unverified_total: int) -> None:
    """409 when accounts with an unverified email would together hold too much, so throwaway
    accounts can never fill the space of everybody else."""
    if unverified_total + size > UNVERIFIED_CAP_BYTES:
        raise ProblemError(
            409,
            title="Verify your email to upload",
            detail="Space for accounts without a verified email is used up. "
            "Verify your email address to go on.",
        )


def _now() -> datetime:
    return datetime.now(UTC)


class UploadService:
    def __init__(
        self,
        session: AsyncSession,
        storage: ObjectStorage,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._session = session
        self._storage = storage
        self._clock = clock

    async def start(
        self,
        user_id: str,
        name: str,
        size: int,
        content_type: str,
        parent_id: uuid.UUID | None = None,
    ) -> UploadTicket:
        """Reserve `size` bytes, create a pending file in the folder `parent_id` (null = root)
        and sign a PUT of exactly that size."""
        name = validate_name(name)
        content_type = normalize_content_type(content_type)
        check_size(size)
        await RateLimiter(self._session, self._clock).use(UPLOAD_STARTS, user_id)
        users = UserRepository(self._session)
        await users.lock_global_quota()
        user = await users.get_for_update(user_id)
        if user is None:  # current_user creates the row first
            raise ProblemError(404, detail="User not found.")
        nodes = NodeRepository(self._session)
        await check_place(nodes, user_id, parent_id)
        check_quota(user, size, await users.total_bytes())
        if not user.email_verified:
            check_unverified_pool(size, await users.unverified_bytes())
        file_id = uuid.uuid4()
        key = object_key(user_id, file_id)
        node = Node(
            id=file_id,
            owner_id=user_id,
            parent_id=parent_id,
            kind=NodeKind.FILE,
            name=name,
            size=size,
            content_type=content_type,
            storage_key=key,
            status=NodeStatus.PENDING,
        )
        await nodes.add(node)
        user.reserved_bytes += size
        await self._session.commit()
        # Signed only after the reservation is committed: a refused request signs nothing.
        put = self._storage.presign_put(
            key, size=size, content_type=content_type, expires_in=UPLOAD_URL_TTL, now=self._clock()
        )
        return UploadTicket(file_id, put.url, put.headers, put.expires_at)

    async def complete(self, user_id: str, file_id: uuid.UUID) -> FileInfo:
        """HEAD the object: the reserved size → ready; a wrong size → delete, release, 409.

        A missing object never releases the reservation. While the signed URL may still be used
        the upload stays pending (409 "Upload not finished", retry later). After that it is
        cancelled (409 "Upload expired", soft-deleted) but its bytes stay reserved; see below.

        An upload whose folder went to trash meanwhile completes there, so nothing is lost.
        """
        nodes = NodeRepository(self._session)
        node = await nodes.get_owned(file_id, user_id, with_trashed=True)
        if node is None or node.kind != NodeKind.FILE or node.storage_key is None:
            raise ProblemError(404, detail="Upload not found.")  # also another user's id
        if node.status == NodeStatus.READY:
            return FileInfo.of(node)
        key = node.storage_key
        await self._session.commit()  # no transaction stays open across a storage call
        stored = await self._call(self._storage.object_size(key))
        if stored is not None and stored != node.size:
            await self._call(self._storage.delete(key))
        # Network calls are done; now lock user then node (the same order as `start`).
        user = await UserRepository(self._session).get_for_update(user_id)
        node = await nodes.get_owned(file_id, user_id, for_update=True, with_trashed=True)
        if user is None or node is None:
            raise ProblemError(409, detail="This upload was cancelled. Start a new one.")
        if node.status == NodeStatus.READY:  # a concurrent complete won
            await self._session.commit()
            return FileInfo.of(node)
        if stored is None and self._url_may_be_used(node):
            await self._session.commit()  # nothing changed; ends the transaction and its locks
            raise ProblemError(
                409,
                title="Upload not finished",
                detail="The file has not been uploaded yet. Finish the upload, then complete it.",
            )
        if stored is None:
            # Storage checks the URL's expiry when a PUT starts, not when its body ends, so a
            # PUT begun just before expiry can still be writing now, and no fixed grace bounds
            # it. Releasing here would let those bytes land outside every counter. The node is
            # hidden (soft delete keeps the key) but `reserved_bytes` stays as it is: the
            # stale-upload sweep is the only releaser of never-seen uploads. It deletes the key,
            # confirms with HEAD that it is gone (or counts it), and only then releases.
            node.deleted_at = self._clock()
            await self._session.commit()
            raise ProblemError(
                409,
                title="Upload expired",
                detail="The upload link expired before the file arrived. Start a new upload.",
            )
        user.reserved_bytes -= node.size
        if stored == node.size:
            node.status = NodeStatus.READY
            user.used_bytes += node.size
            await self._session.commit()
            return FileInfo.of(node)
        # The wrong-size object was deleted above, so its reservation can go now; the marker
        # keeps the stale-upload sweep from releasing it a second time.
        node.deleted_at = node.released_at = self._clock()
        await self._session.commit()
        raise ProblemError(409, detail="The size does not match. Start a new upload.")

    async def cancel(self, user_id: str, file_id: uuid.UUID) -> None:
        """Hide an unfinished upload, so it can never be completed.

        Its bytes stay reserved: the signed URL still works until it expires. The next sweep
        after that deletes the key and releases them, without the long wait it gives an upload
        that may still be on its way.
        """
        node = await NodeRepository(self._session).get_owned(
            file_id, user_id, for_update=True, with_trashed=True
        )
        if node is None or node.kind != NodeKind.FILE:
            raise ProblemError(404, detail="Upload not found.")  # also another user's id
        if node.status == NodeStatus.READY:
            await self._session.commit()  # ends the transaction and its lock
            raise ProblemError(409, detail="This upload is already finished.")
        node.deleted_at = self._clock()
        await self._session.commit()

    def _url_may_be_used(self, node: Node) -> bool:
        """True until the PUT URL signed at `start` has expired, plus a grace for clock skew."""
        return self._clock() < node.created_at + UPLOAD_URL_TTL + UPLOAD_URL_GRACE

    @staticmethod
    async def _call[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StorageError as exc:
            raise ProblemError(503, detail="File storage is unavailable.") from exc


def get_upload_service(
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UploadService:
    try:
        storage = S3Storage.from_settings(settings)
    except StorageError as exc:
        raise ProblemError(503, detail="File storage is unavailable.") from exc
    return UploadService(session, storage)
