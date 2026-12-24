"""Watch-recency helper shared by the scanner's repository and its callers.

Internal to the ``scanner`` package — not part of the public API.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from mediaman.shared.format import ensure_tz as _ensure_tz
from mediaman.shared.time import now_utc

#: Days without a watch before a title counts as idle.
INACTIVITY_DAYS = 30


def is_inactive(watch_history: Sequence[Mapping[str, object]], inactivity_days: int) -> bool:
    """Return True if the item has been inactive for at least *inactivity_days*.

    An item with no watch history at all is considered inactive (the
    "never watched" case). An item with watch history is considered
    inactive only when the most recent watch event is older than
    *inactivity_days*.

    A watch-history entry whose ``viewed_at`` is ``None`` (some Plex
    responses include in-progress entries with no completion timestamp)
    is filtered out. If filtering leaves zero usable entries the item
    is treated as having been watched recently — i.e. **not inactive**
    — so we fail safe rather than call a title idle off an unusable
    history. This also avoids the ``ValueError`` ``max(empty_iter)`` would
    raise on empty input.

    Args:
        watch_history: List of watch-history dicts, each containing at
            minimum a ``"viewed_at"`` key with a datetime value.
        inactivity_days: Minimum days without a watch event.

    Returns:
        ``True`` when the item should be considered inactive.
    """
    if not watch_history:
        return True
    now = now_utc()
    timestamps = [
        _ensure_tz(viewed)
        for h in watch_history
        if isinstance(viewed := h.get("viewed_at"), datetime)
    ]
    if not timestamps:
        # Watch history exists but every entry is missing a timestamp.
        # Treat as "watched recently" (fail safe): the alternative, falling
        # through to the "no history" branch, would call the title idle.
        return False
    most_recent = max(timestamps)
    return (now - most_recent).days >= inactivity_days
