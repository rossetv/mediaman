"""Whether an install's library still belongs to Sonarr and Radarr.

One with their settings saved and no library brought into mediaman may still have them
running, and they download again whatever is removed from disk, so nothing is deleted there.
"""

from __future__ import annotations

import sqlite3

#: The page that brings a library in, also once setup has finished.
MOVE_IN_PATH = "/setup/source?single=1"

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


def arr_is_configured(conn: sqlite3.Connection) -> bool:
    """Whether Radarr or Sonarr has both an address and an API key saved.

    Reads the raw rows without decrypting, so a key that cannot be read still counts as set.
    """
    rows = conn.execute(
        "SELECT key FROM settings WHERE value IS NOT NULL AND value != ''"
        " AND key IN ('radarr_url', 'radarr_api_key', 'sonarr_url', 'sonarr_api_key')"
    ).fetchall()
    keys = {r[0] for r in rows}
    return {"radarr_url", "radarr_api_key"} <= keys or {"sonarr_url", "sonarr_api_key"} <= keys


def _moved_in(conn: sqlite3.Connection) -> bool:
    """Whether a move from the apps has finished, as its audit entry says; with no entry at
    all, whether any title of theirs was brought across."""
    finished = conn.execute(
        "SELECT MAX(detail NOT LIKE '%\"failed\":true%') FROM audit_log"
        " WHERE action = 'sec:migrate.arr_applied'"
    ).fetchone()[0]
    if finished is not None:
        return bool(finished)
    return conn.execute("SELECT 1 FROM arr_id_map LIMIT 1").fetchone() is not None


def library_still_in_arr(conn: sqlite3.Connection) -> bool:
    """Whether Sonarr or Radarr is set up and its library was never brought in."""
    return arr_is_configured(conn) and not _moved_in(conn)
