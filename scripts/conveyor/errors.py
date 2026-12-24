"""What can go wrong on the machine."""

from __future__ import annotations


class HostError(RuntimeError):
    """A command failed or a precondition does not hold. The message is fixed wording that may
    go to Linear; command output a session could control stays in `detail` (local log only)."""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


class FetchError(HostError):
    """Fetching main failed (network down, GitHub 5xx, WSL woke without network). Nothing in
    the checkout is suspect, so the conveyor retries later instead of halting (DRO-76)."""


def log_detail(exc: Exception) -> str:
    """Command output behind an error, for the local log only (never Linear)."""
    return exc.detail if isinstance(exc, HostError) else type(exc).__name__
