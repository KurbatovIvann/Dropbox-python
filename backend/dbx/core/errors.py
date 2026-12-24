"""Why a request cannot be served, in the application's own terms.

Services and repositories raise these and know nothing about HTTP. `dbx.api.problems` gives each
class its status code; a job may handle them in another way.
"""


class AppError(Exception):
    """`detail` is shown to the user, so it never holds internals. `title` is the short name of
    the problem, and `code` lets the interface recognise it."""

    def __init__(self, detail: str, *, title: str | None = None, code: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.title = title
        self.code = code


class InvalidInputError(AppError):
    """The request is well formed, but a value in it breaks a rule."""


class ForbiddenError(AppError):
    """The user may not do this, and may know that it exists."""


class NotFoundError(AppError):
    """It does not exist or is not the user's; the answer never says which."""


class ConflictError(AppError):
    """Not possible in the current state."""


class FileTooLargeError(AppError):
    """Over the limit for one file."""


class NoPreviewError(AppError):
    """This kind of file is not shown in the browser."""


class RateLimitedError(AppError):
    """Too many uses in this window; the next one begins in `retry_after_s` seconds."""

    def __init__(self, detail: str, *, retry_after_s: int) -> None:
        super().__init__(detail)
        self.retry_after_s = retry_after_s


class StorageFullError(AppError):
    """The account or the whole service is out of space."""


class UnavailableError(AppError):
    """Something the application needs is not configured or does not answer."""
