"""What a person is told of a library folder mediaman could not write to when it was chosen, and
where they choose it again. Any other folder away has its disk away.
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
#: What is said of such a folder where a member may read it: no cause.
TO_A_MEMBER = "An admin has to look at the library first."


def words(asks: Asks) -> str:
    """What an admin is told of such a folder."""
    return f"mediaman can’t write to the {asks.folder} folder. Check its permissions."


def pages(conn: sqlite3.Connection) -> dict[str, Asks]:
    """By path, each library folder that could not be written to when it was chosen."""
    waiting = set(presence.unmarked(conn))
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
        # downloads/say.js still reads `unwritable`, which is true of every one.
        found[root["path"]] = Asks(folder, page, unwritable=True)
    return found


def titles(conn: sqlite3.Connection) -> dict[tuple[str, int], Asks]:
    """The titles, as (``movie`` or ``tv``, id), in one of those folders."""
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
