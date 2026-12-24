"""An in-memory ObjectStorage for unit tests (no network)."""

import asyncio
from datetime import datetime, timedelta

from dbx.repositories.storage import PresignedGet, PresignedPut, StorageError


class FakeStorage:
    """Objects by key; records every presign and delete; can fail or hang on demand."""

    def __init__(self) -> None:
        self.objects: dict[str, int] = {}
        self.presigned: list[tuple[str, int, str]] = []
        self.presigned_gets: list[tuple[str, str, timedelta]] = []
        self.deleted: list[str] = []
        self.error: str | None = None
        self.hang = False

    def presign_put(
        self, key: str, *, size: int, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedPut:
        self.presigned.append((key, size, content_type))
        return PresignedPut(
            f"https://storage.test/{key}?sig", {"Content-Type": content_type}, now + expires_in
        )

    def presign_get(
        self, key: str, *, filename: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet:
        self.presigned_gets.append((key, filename, expires_in))
        return PresignedGet(f"https://storage.test/{key}?get-sig", now + expires_in)

    def presign_inline(
        self, key: str, *, name: str, content_type: str, expires_in: timedelta, now: datetime
    ) -> PresignedGet:
        return PresignedGet(f"https://storage.test/{key}?as={content_type}", now + expires_in)

    async def object_size(self, key: str) -> int | None:
        self._maybe_fail()
        return self.objects.get(key)

    async def delete(self, key: str) -> None:
        self._maybe_fail()
        self.deleted.append(key)
        self.objects.pop(key, None)

    async def check_bucket(self) -> None:
        if self.hang:
            await asyncio.sleep(10)
        self._maybe_fail()

    def _maybe_fail(self) -> None:
        if self.error:
            raise StorageError(self.error)
