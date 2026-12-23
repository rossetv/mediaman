"""What a person is told of an empty library folder that waits for their yes, and where they
give it. ``presence.waiting`` says which folders wait: any other folder away has its disk away.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from mediaman.domain.engine import config_store
from mediaman.domain.engine.importing.run import disk_is_away
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.reasons import plain_reason

_FOLDERS = {"movie": "films", "tv": "TV"}


def words(kind: str) -> str:
    """What an admin is told of the waiting folder of films (``movie``) or shows (``tv``)."""
    return f"The {_FOLDERS[kind]} folder is empty. Say whether its disk is connected."


def viewer_words(kind: str) -> str:
    """The same as whoever cannot answer it is told it."""
    return f"The {_FOLDERS[kind]} folder is empty. It waits for an admin."


def pages(conn: sqlite3.Connection) -> dict[str, str]:
    """By path, each library folder that waits, with the page of Settings that asks about it."""
    waiting = set(presence.waiting(conn))
    if not waiting:
        return {}
    libraries: dict[int, str] = {}
    for settings in config_store.list_library_settings(conn):
        libraries.setdefault(settings["root_folder_id"], settings["plex_library_id"])
    return {
        root["path"]: f"settings/files/library-{libraries[root['id']]}"
        if root["id"] in libraries
        else "settings/files"
        for root in store.list_root_folders(conn)
        if root["path"] in waiting
    }


def titles(conn: sqlite3.Connection) -> dict[tuple[str, int], str]:
    """The titles, as (``movie`` or ``tv``, id), whose library folder waits, with its page."""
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
    waiting: Mapping[tuple[str, int], str], kind: str, title_id: int, last_error: str
) -> str:
    """Why a held download is held, for a person; *waiting* is what ``titles`` gives."""
    if (kind, title_id) in waiting and disk_is_away("held", last_error):
        return words(kind)
    return plain_reason(last_error)
