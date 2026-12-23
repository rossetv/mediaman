"""Imports from Sonarr and Radarr: whether one is being applied, and how far one got."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator

#: The page that brings a library in, also once setup has finished.
MOVE_IN_PATH = "/settings/overview/library"

#: The audit events of an import: its start, written only for an app none of whose titles is
#: here yet, and its end, which says ``failed`` where it stopped part-way.
MOVE_STARTED = "migrate.arr_started"
MOVE_APPLIED = "migrate.arr_applied"

#: The settings an admin removes to say the apps are no longer used.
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

_MISSING_KEY = "move_files_missing"

# What each app holds: the kind of its titles, in arr_id_map and in an import's audit counts.
_TITLES = {"sonarr": "series", "radarr": "movie"}


def saved_apps(conn: sqlite3.Connection) -> list[str]:
    """The apps with both an address and an API key saved.

    Reads the raw rows without decrypting, so a key that cannot be read still counts as set.
    """
    rows = conn.execute(
        "SELECT key FROM settings WHERE value IS NOT NULL AND value != ''"
        " AND key IN ('radarr_url', 'radarr_api_key', 'sonarr_url', 'sonarr_api_key')"
    ).fetchall()
    keys = {r[0] for r in rows}
    return [app for app in _TITLES if {f"{app}_url", f"{app}_api_key"} <= keys]


def arr_is_configured(conn: sqlite3.Connection) -> bool:
    """Whether Radarr or Sonarr is set up."""
    return bool(saved_apps(conn))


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


def unfinished_moves(conn: sqlite3.Connection) -> list[str]:
    """The apps an import was started of that never finished, their settings saved or not. An
    admin removing the apps' settings since, as for apps no longer used, gives it up."""
    started: dict[str, int] = {}
    for at, line in conn.execute(
        "SELECT id, detail FROM audit_log WHERE action = ? ORDER BY id", (f"sec:{MOVE_STARTED}",)
    ).fetchall():
        apps = _detail(line or "").get("apps")
        started |= dict.fromkeys(apps, at) if isinstance(apps, list) else {}
    return [
        app
        for app in _TITLES
        if app in started and not _moved_in(conn, app) and not _given_up(conn, started[app])
    ]


def _given_up(conn: sqlite3.Connection, since: int) -> bool:
    rows = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'sec:settings.write' AND id > ?"
        " AND detail LIKE '%\"removed\"%'",
        (since,),
    )
    for (line,) in rows:
        removed = _detail(line).get("removed")
        if isinstance(removed, list) and set(ARR_SETTING_KEYS) <= set(removed):
            return True
    return False


def note_missing_files(conn: sqlite3.Connection, missing: dict[str, int]) -> None:
    """Remember how many files each app of *missing* listed that an import did not find; joins
    the caller's transaction."""
    left = {**_missing_files(conn), **missing}
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
        (_MISSING_KEY, json.dumps({app: n for app, n in left.items() if n})),
    )


def _missing_files(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_MISSING_KEY,)).fetchone()
    return {} if row is None else dict(json.loads(row[0]))


def moves_with_more(conn: sqlite3.Connection) -> list[str]:
    """The apps another import may bring more from: one never finished, or that left files out
    because they were not on disk."""
    missing = _missing_files(conn)
    unfinished = unfinished_moves(conn)
    return [app for app in _TITLES if app in unfinished or missing.get(app)]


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
