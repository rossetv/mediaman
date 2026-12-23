"""What the setup page and Settings' Overview show an admin.

All of it comes from the database and what mediaman already holds: neither Plex nor a media
disk is asked, so the page opens at once whatever is away.

``adopt_run`` is imported where it is used: it loads the engine, which an app with the engine
switched off does not load at its start.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.domain.mail.provider import REQUIRED_SETTINGS, chosen_provider
from mediaman.domain.setup import plex_server
from mediaman.domain.setup.progress import SOURCE_KEY, read_progress
from mediaman.platform.storage import _FORBIDDEN_ROOTS
from mediaman.shared import arr_move
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: What an admin may say they do not need, as ``overview_hidden`` saves it.
HIDEABLE = ("email", "address", "delete")
_APPS = ("sonarr", "radarr")
#: How long a download that has arrived is still this person's title to show.
_DONE_SHOWN = timedelta(days=1)


def _is_saved(conn: sqlite3.Connection, key: str) -> bool:
    """Whether *key* holds a value, read raw so that a secret is not decrypted."""
    row = conn.execute("SELECT 1 FROM settings WHERE key = ? AND value != ''", (key,)).fetchone()
    return row is not None


def _folders(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """The kind and folder of each library that has a folder, by library id."""
    rows = conn.execute(
        "SELECT l.plex_library_id, l.kind, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id ORDER BY l.plex_library_id"
    )
    return {row[0]: (row[1], row[2]) for row in rows}


def _plex(conn: sqlite3.Connection) -> dict[str, Any]:
    from mediaman.domain.setup import adopt_run

    url = get_string_setting(conn, "plex_url")
    if not url or not _is_saved(conn, "plex_token"):
        return {"state": "none", "url": None}
    ticked = adopt_run.chosen_libraries(conn)
    # Libraries chosen on another server are still to be chosen on this one.
    if not ticked or plex_server.is_another(conn):
        state = "no_libraries"
    else:
        state = "ok" if _folders(conn).keys() & set(ticked) else "no_folders"
    return {"state": state, "url": url}


def _library(conn: sqlite3.Connection, source: str | None, finished: bool) -> dict[str, Any]:
    from mediaman.domain.engine import adopt_plex
    from mediaman.domain.setup import adopt_run

    apps = [app for app in _APPS if arr_move._moved_in(conn, app)]
    more = arr_move.moves_with_more(conn)
    # A move that brought no app's library in has answered nothing.
    if source == "arr" and not apps:
        source = None
    (came,) = conn.execute(
        "SELECT COUNT(*) FROM arr_id_map WHERE arr_kind IN ('series', 'movie')"
    ).fetchone()
    if source == "plex_pending":
        state = "reading"
    elif came and not apps:
        state = "partly"
    else:
        state = source or ("arr" if apps else "ask")
    return {
        "state": state,
        # Setup offers the move until it ends; after it, an install that kept the apps'
        # settings, and one whose move may bring more.
        "open": not finished or arr_move.arr_is_configured(conn) or bool(more),
        "more": more,
        # Files the last reading of Plex did not find, which another may.
        "unfound": adopt_plex.files_not_found(conn),
        "apps": apps,
        "came": came,
        # Whether mediaman has a file of any film or show.
        "held": adopt_plex.holds_files(conn),
        # Libraries turned on since the last reading of Plex.
        "unread": len(adopt_run.unread_libraries(conn)),
        "read": not adopt_run.needs_scan(conn),
    }


def reading_due(conn: sqlite3.Connection, source: str | None) -> bool:
    """Whether finishing setup must have Plex read into the library: nothing says what it holds,
    a reading is still owed, only one of the two apps' libraries came over, or a library was
    turned on since the last reading.
    """
    from mediaman.domain.setup import adopt_run

    if _plex(conn)["state"] != "ok":
        return False
    library = _library(conn, source, finished=False)
    if library["state"] in ("ask", "partly", "reading"):
        return True
    if library["state"] == "empty":
        return False
    one_app = library["state"] == "arr" and len(library["apps"]) == 1
    return one_app or bool(adopt_run.unread_libraries(conn))


def _first(conn: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    """The oldest title *username* asked for that is on its way or just arrived."""
    rows = conn.execute(
        "SELECT r.media_type, r.tmdb_id, COALESCE(m.title, s.title), COALESCE(m.year, s.year)"
        " FROM user_download_requests r JOIN admin_users u ON u.id = r.user_id"
        " LEFT JOIN engine_movies m ON r.media_type = 'movie' AND m.tmdb_id = r.tmdb_id"
        " LEFT JOIN engine_series s ON r.media_type = 'tv' AND s.tmdb_id = r.tmdb_id"
        " WHERE u.username = ? AND (r.done_at IS NULL OR r.done_at >= ?)"
        " ORDER BY r.requested_at, r.id",
        (username, (now_utc() - _DONE_SHOWN).isoformat()),
    )
    for kind, tmdb_id, title, year in rows:
        try:
            told = catalog.held_details(kind, tmdb_id) or {}
        except Exception as exc:  # whatever TMDB's last answer failed with, kept for a while
            logger.warning("setup.details_unread kind=%s error=%s", kind, type(exc).__name__)
            told = {}
        title = title or told.get("title")
        if title:
            return {
                "key": f"{kind}-{tmdb_id}",
                "kind": kind,
                "title": title,
                "year": year or told.get("year"),
                "poster_url": catalog.tmdb_image_url(told.get("poster_url"), "w342"),
            }
    return None


def _old(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """What Sonarr and Radarr still hold up, while their settings are saved."""
    apps = arr_move.saved_apps(conn)
    if not apps:
        return None
    waiting = [app for app in apps if not arr_move._moved_in(conn, app)]
    if waiting:
        return {"state": "in", "apps": waiting, "title": None}
    # Imported here: an install that never had the apps loads none of the engine for this.
    from mediaman.domain.engine.migrate import rekey

    if rekey.blocked(conn):
        held = rekey._holding(conn)
        return {"state": "swap", "apps": apps, "title": held[0] if held else None}
    return {"state": "left", "apps": apps, "title": None}


def _email(conn: sqlite3.Connection) -> str | None:
    """The address email is sent from, once everything its provider needs is saved."""
    provider = chosen_provider(get_string_setting(conn, "mail_provider"))
    if not all(_is_saved(conn, key) for key in REQUIRED_SETTINGS[provider]):
        return None
    return get_string_setting(conn, f"{provider}_from_address")


def _within(folder: str, root: str) -> bool:
    return folder == root or folder.startswith(root.rstrip("/") + "/")


def _delete(conn: sqlite3.Connection) -> dict[str, Any]:
    """Whether mediaman may delete from the folder of every library it scans, and the line that
    would let it. Folders are compared as text: the deletion's own check looks at the disk.
    """
    from mediaman.domain.setup import adopt_run

    ticked = set(adopt_run.chosen_libraries(conn))
    folders = list(dict.fromkeys(p for lib, (_, p) in _folders(conn).items() if lib in ticked))
    # A folder no delete root may be, or one the variable's separators would cut in two.
    if any(f in _FORBIDDEN_ROOTS or ":" in f or "," in f for f in folders):
        return {"state": "cannot", "line": None}
    configured = read_delete_allowed_roots_setting(conn, quiet=True)
    usable = [
        os.path.normpath(root)
        for root in configured
        if os.path.isabs(root) and os.path.normpath(root) not in _FORBIDDEN_ROOTS
    ]
    # One root that may not be used and nothing at all is deleted.
    allowed = usable if len(usable) == len(configured) else []
    lacking = [f for f in folders if not any(_within(f, root) for root in allowed)]
    if folders and not lacking:
        return {"state": "ok", "line": None}
    if not folders:
        return {"state": "none", "line": None}
    line = "MEDIAMAN_DELETE_ROOTS: " + ":".join(dict.fromkeys([*usable, *lacking]))
    return {"state": "some" if len(lacking) < len(folders) else "none", "line": line}


def asks(
    conn: sqlite3.Connection, listed: Iterable[tuple[Sequence[str], int]] = ()
) -> list[dict[str, Any]]:
    """The empty library folders a person is to say are connected, as ``{id, path, warning}``;
    *listed* as ``presence.warning`` takes it."""
    if engine_mode() != "on":
        return []
    from mediaman.domain.engine.library import presence, store

    waiting = set(presence.waiting(conn))
    return [
        {"id": r["id"], "path": r["path"], "warning": presence.warning(conn, r["path"], listed)}
        for r in store.list_root_folders(conn)
        if r["path"] in waiting
    ]


def admin_state(conn: sqlite3.Connection, username: str, *, look: bool = True) -> dict[str, Any]:
    """What an admin is told of the parts of setup; ``source`` is how the library question was
    answered (``arr``, ``plex``, ``plex_pending``, ``empty`` or None). Without *look* no disk is
    waited for, as ``read_state`` says.
    """
    source = get_string_setting(conn, SOURCE_KEY) or None
    state = read_state(conn, username, source, look=look)
    return {**state, "admin": True, "source": source}


def read_state(
    conn: sqlite3.Connection, username: str, source: str | None, *, look: bool = True
) -> dict[str, Any]:
    """Everything the page shows the admin *username*; *source* is how the library question was
    answered, or None. Without *look* no disk is waited for, and ``asks``, which needs one, is
    left empty.
    """
    progress = read_progress(conn)
    hidden = get_setting(conn, "overview_hidden", default=[])
    return {
        "user": username,
        "mode": engine_mode(),
        "finished": progress["finished"],
        "progress": progress,
        "plex": _plex(conn),
        "tmdb": _is_saved(conn, "tmdb_read_token"),
        "library": _library(conn, source, progress["finished"]),
        # What can be asked for: a kind of library with a folder. Anime is asked for as TV.
        "kinds": sorted(
            {"movie" if kind == "movie" else "tv" for kind, _ in _folders(conn).values()}
        ),
        "first": _first(conn, username),
        "old": _old(conn),
        "email": _email(conn),
        "address": get_string_setting(conn, "base_url") or None,
        "delete": _delete(conn),
        "asks": asks(conn) if look else [],
        "hidden": [k for k in HIDEABLE if isinstance(hidden, list) and k in hidden],
    }
