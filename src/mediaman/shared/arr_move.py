"""Imports from Sonarr and Radarr: whether one is being applied, and how far one got."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator

#: The audit events of an import: its start, written only for an app none of whose titles is
#: here yet, and its end, which says ``failed`` where it stopped part-way.
MOVE_STARTED = "migrate.arr_started"
MOVE_APPLIED = "migrate.arr_applied"

#: What an older version saved of the other apps.
ARR_SETTING_KEYS = (
    "sonarr_url",
    "sonarr_public_url",
    "sonarr_api_key",
    "radarr_url",
    "radarr_public_url",
    "radarr_api_key",
)

#: What a person is told where a delete is refused for it.
MOVE_IN_FIRST = "Nothing was deleted: a library is being brought in. Try again when that is done."

# What each app holds: the kind of its titles, in arr_id_map and in an import's audit counts.
_TITLES = {"sonarr": "series", "radarr": "movie"}


def has_titles_from(conn: sqlite3.Connection, app: str) -> bool:
    """Whether any title of *app* has been brought across."""
    row = conn.execute(
        "SELECT 1 FROM arr_id_map WHERE service = ? AND arr_kind = ? LIMIT 1", (app, _TITLES[app])
    ).fetchone()
    return row is not None


def _detail(line: str) -> dict[str, object]:
    """The detail of a security event's line, ``actor=… ip=… {json}``; empty where unreadable."""
    try:
        found = json.loads(line.rpartition(" ip=")[2].partition(" ")[2])
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _moved_in(conn: sqlite3.Connection, app: str) -> bool:
    """Whether *app*'s library was brought in: an import of it that finished says so. With no
    such line, its titles being here says so, unless one started and never finished, as a
    restart leaves it. An older import names no app, only the kinds of title it counted."""
    rows = conn.execute(
        "SELECT action, detail FROM audit_log WHERE action IN (?, ?)",
        (f"sec:{MOVE_STARTED}", f"sec:{MOVE_APPLIED}"),
    ).fetchall()
    unfinished = False
    for action, line in rows:
        detail = _detail(line or "")
        apps = detail.get("apps")
        named = app in apps if isinstance(apps, list) else None
        if action == f"sec:{MOVE_STARTED}":
            unfinished = unfinished or bool(named)
        elif detail.get("failed"):
            # One that names its apps wrote a start line where that matters.
            unfinished = unfinished or named is None
        elif named or (named is None and _TITLES[app] in detail):
            return True
    return not unfinished and has_titles_from(conn, app)


# A count, so that of two imports the first to end does not clear it for the other.
_applying = 0
_applying_lock = threading.Lock()


@contextlib.contextmanager
def applying_an_import() -> Iterator[None]:
    """Mark an import as being applied in this process until the block ends."""
    global _applying
    with _applying_lock:
        _applying += 1
    try:
        yield
    finally:
        with _applying_lock:
            _applying -= 1


def library_still_in_arr(conn: sqlite3.Connection) -> bool:
    """Whether an import from another app is being applied in this process right now."""
    return _applying > 0
