"""Whether an install's library still belongs to Sonarr and Radarr.

One with their settings saved and not everything brought into mediaman may still have them
running, and they download again whatever is removed from disk, so nothing is deleted there.
"""

from __future__ import annotations

import json
import sqlite3

#: The page that brings a library in, also once setup has finished.
MOVE_IN_PATH = "/setup/source?single=1"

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
MOVE_IN_FIRST = (
    "Nothing was deleted: Sonarr or Radarr is still set up and its library has not been brought"
    " into mediaman, so it would download this again. An admin can bring it in, or remove their"
    " settings, under Settings → Overview."
)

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


_saved_apps = saved_apps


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


def library_still_in_arr(conn: sqlite3.Connection) -> bool:
    """Whether an app still set up has a library that was never brought in."""
    return not all(_moved_in(conn, app) for app in saved_apps(conn))
