"""Keep a library item for 7, 30 or 90 days, or for good, for the web and for tools.

Only an admin keeps. The item's row and its keep are written in one transaction with the audit
row, so a keep and its history line never part.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
from dataclasses import dataclass

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.scheduled_actions import resolve_keep_decision
from mediaman.shared.time import now_utc
from mediaman.web.models import VALID_KEEP_DURATIONS
from mediaman.web.repository.kept import KeepRow
from mediaman.web.repository.library_api import KeepChanged, NotFound, apply_keep_in_tx

logger = logging.getLogger(__name__)

DURATIONS = tuple(VALID_KEEP_DURATIONS)


class KeepRefused(Exception):
    """A keep that was not made. *error* is the machine word: forbidden, invalid_duration,
    not_found or keep_changed."""

    def __init__(self, error: str, status: int, message: str) -> None:
        super().__init__(message)
        self.error = error
        self.status = status
        self.message = message


@dataclass(frozen=True)
class KeepResult:
    id: str
    duration: str
    deletion_running: bool
    action: str
    execute_at: str | None
    kept_at: str


def kept_words(duration: str) -> str:
    """What the record of a keep for *duration* starts with."""
    return "Kept forever" if duration == "forever" else f"Kept for {duration}"


def keep_item(
    conn: sqlite3.Connection,
    media_id: str,
    duration: str,
    *,
    user: str,
    role: str,
    via: str = "web",
    read: KeepRow | None = None,
    guarded: bool = False,
) -> KeepResult:
    """Keep *media_id* for *duration* ("7 days", "30 days", "90 days" or "forever"), replacing
    any earlier keep. With *guarded*, the keep in force must still be *read* (None for no keep).
    *via* names the door the keep came through, for the history line.

    Raises:
        KeepRefused: for a non-admin, a duration that is not offered, an unknown item or a keep
            that changed since it was read.
    """
    if role != "admin":
        raise KeepRefused("forbidden", 403, "Only an admin can keep a title.")
    if duration not in VALID_KEEP_DURATIONS:
        raise KeepRefused(
            "invalid_duration", 400, f"Duration must be one of {', '.join(DURATIONS)}."
        )
    now = now_utc()
    decision = resolve_keep_decision(duration, days=VALID_KEEP_DURATIONS[duration], now=now)
    detail = f"{kept_words(duration)} by admin ({user})"
    if via != "web":
        detail += f" via {via}"
    try:
        deletion_running = apply_keep_in_tx(
            conn,
            media_id=media_id,
            action=decision.action,
            execute_at=decision.execute_at,
            now_iso=now.isoformat(),
            snooze_label=duration,
            new_token=secrets.token_urlsafe(32),
            audit_detail=detail,
            actor=user,
            guarded=guarded,
            read=read,
        )
    except NotFound:
        raise KeepRefused("not_found", 404, "No such title in the library.") from None
    except KeepChanged:
        raise KeepRefused("keep_changed", 409, "The keep changed since it was read.") from None
    logger.info(
        "Media item %s protected for %s by %s", media_id, duration, _sanitise_log_field(user)
    )
    return KeepResult(
        id=media_id,
        duration=duration,
        deletion_running=deletion_running,
        action=decision.action,
        execute_at=decision.execute_at,
        kept_at=now.isoformat(),
    )
