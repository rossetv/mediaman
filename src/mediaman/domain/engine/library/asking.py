"""What a person is told of an empty library folder that waits for their yes, and where they
give it. ``presence.waiting`` says which folders wait: any other folder away has its disk away.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from mediaman.domain.engine import config_store
from mediaman.domain.engine.api import Asks
from mediaman.domain.engine.importing.run import disk_is_away
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.reasons import plain_reason

_FOLDERS = {"movie": "films", "tv": "TV", "anime": "anime"}


def words(asks: Asks) -> str:
    """What an admin is told of a waiting folder."""
    if asks.unwritable:
        return f"mediaman can’t write to the {asks.folder} folder. Check its permissions."
    return f"The {asks.folder} folder is empty. Say whether its disk is connected."


def viewer_words(folder: str) -> str:
    """The same as whoever cannot answer it is told it."""
    return f"The {folder} folder is empty. It waits for an admin."


def pages(conn: sqlite3.Connection) -> dict[str, Asks]:
    """By path, each library folder that waits."""
    waiting = set(presence.waiting(conn))
    if not waiting:
        return {}
    libraries = config_store.list_library_settings(conn)
    found = {}
    for root in store.list_root_folders(conn):
        if root["path"] not in waiting:
            continue
        users = [s for s in libraries if s["root_folder_id"] == root["id"]]
        # A folder that TV and anime share is the TV folder.
        first = min(users, key=lambda s: s["kind"] == "anime", default=None)
        page = f"settings/files/library-{first['plex_library_id']}" if first else "settings/files"
        folder = _FOLDERS[(first or root)["kind"]]
        found[root["path"]] = Asks(folder, page, presence.is_unmarked(conn, root["path"]))
    return found


def titles(conn: sqlite3.Connection) -> dict[tuple[str, int], Asks]:
    """The titles, as (``movie`` or ``tv``, id), whose library folder waits."""
    found = pages(conn)
    if not found:
        return {}
    rows = conn.execute(
        "SELECT 'movie' AS kind, t.id, r.path FROM engine_movies t"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " UNION ALL SELECT 'tv', t.id, r.path FROM engine_series t"
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
    )
    return {(row["kind"], row["id"]): found[row["path"]] for row in rows if row["path"] in found}


def held_reason(
    waiting: Mapping[tuple[str, int], Asks], kind: str, title_id: int, last_error: str
) -> str:
    """Why a held download is held, for a person; *waiting* is what ``titles`` gives."""
    asks = waiting.get((kind, title_id))
    if asks and disk_is_away("held", last_error):
        return words(asks)
    return plain_reason(last_error)
