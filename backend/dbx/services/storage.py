"""Opening the configured object storage, for the entry points that build the services."""

from dbx.core.config import Settings
from dbx.core.errors import UnavailableError
from dbx.repositories.storage import ObjectStorage, S3Storage, StorageError

__all__ = ["ObjectStorage", "open_storage"]


def open_storage(settings: Settings) -> ObjectStorage:
    """No I/O. `UnavailableError` when storage is not configured or its endpoint is malformed."""
    try:
        return S3Storage.from_settings(settings)
    except StorageError as exc:
        raise UnavailableError("File storage is unavailable.") from exc
