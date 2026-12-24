"""Unhandled errors go to Sentry (ADR-005): what broke and where, never for whom.

The message of an exception, a local variable or a request can hold an email address, a file
name, a token or a signed link. None of them is collected, and `_strip` sends on only what is
listed in it, so a new version of the SDK cannot add to it either.
"""

import asyncio
import logging
from typing import Any

import sentry_sdk
from sentry_sdk.types import Event, Hint
from sentry_sdk.utils import BadDsn

from dbx.core.config import Settings

log = logging.getLogger(__name__)

FLUSH_TIMEOUT_S = 2.0
_EVENT_KEYS = {
    "event_id",
    "timestamp",
    "platform",
    "level",
    "release",
    "environment",
    "sdk",
    "tags",
}
_FRAME_KEYS = {"filename", "module", "function", "lineno", "in_app"}


def start_error_tracking(settings: Settings) -> None:
    """Without a DSN, as on a laptop and in tests, nothing is sent. A wrong one must not stop the
    API: it is logged, without its value."""
    if not settings.sentry_dsn:
        return
    try:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.environment,
            release=settings.release,
            # They add requests, SQL and log lines. `report_error` is the only source.
            default_integrations=False,
            auto_enabling_integrations=False,
            auto_session_tracking=False,
            data_collection={"user_info": False, "stack_frame_variables": False},
            before_send=_strip,
        )
    except BadDsn:
        log.warning("SENTRY_DSN is malformed: errors are not reported")


async def report_error(exc: Exception, *, route: str) -> None:
    """Send the error and wait until it is sent: after a request the host may freeze the process.

    `route` is a template such as `GET /files/{file_id}`, never the address with its ids.
    """
    if not sentry_sdk.is_initialized():
        return
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("route", route)
        scope.capture_exception(exc)
    await asyncio.to_thread(sentry_sdk.flush, FLUSH_TIMEOUT_S)


def _strip(event: Event, _hint: Hint) -> Event:
    kept: Event = {key: value for key, value in event.items() if key in _EVENT_KEYS}  # type: ignore[assignment]
    exceptions = event.get("exception", {}).get("values", [])
    kept["exception"] = {"values": [_strip_exception(exc) for exc in exceptions]}
    return kept


def _strip_exception(exc: dict[str, Any]) -> dict[str, Any]:
    frames = (exc.get("stacktrace") or {}).get("frames", [])
    return {
        "type": exc.get("type"),
        "module": exc.get("module"),
        "stacktrace": {
            "frames": [
                {key: value for key, value in frame.items() if key in _FRAME_KEYS}
                for frame in frames
            ]
        },
    }
