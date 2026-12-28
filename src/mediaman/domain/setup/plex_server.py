"""Whether the Plex server being talked to is the one the libraries were chosen on.

A library's id means nothing on another server. So what is kept by id (the ticks, each library's
kind and folder, its cleanup limit) is read, and anything deleted by it, only with the server it
was kept for: :func:`is_known_server` is asked first by every reading of Plex and every pass.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta

import defusedxml.ElementTree as ET

from mediaman.domain.setup.progress import PENDING, SOURCE_KEY
from mediaman.platform.db import note_in_passing, write_transaction
from mediaman.platform.http import SafeHTTPClient
from mediaman.shared.settings_reader import get_setting, get_string_setting
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

#: The machine identifier of that server.
_SERVER_KEY = "setup_plex_server"
#: Where Plex was while no server had been noted: one at another address may be another.
ADDRESS_KEY = "setup_plex_address"
#: Why the server is not known, while it is not: a key of ``_TROUBLE``.
_TROUBLE_KEY = "setup_plex_other"
#: The server the person was told is another, before a save forgets the old one's choices.
_TOLD_KEY = "setup_plex_told"

#: When Plex last answered, in ``engine_meta``; written no oftener than this.
_ANSWERED_KEY = "plex_answered_at"
_ANSWERED_EVERY = timedelta(minutes=1)

#: What an admin is told while the server is not known.
_TROUBLE = {
    "other": "Plex is another server than the one your libraries were chosen on, so mediaman"
    " reads none of it and deletes nothing. Save your libraries again to carry on.",
    "moved": "Plex is at another address than when your libraries were chosen and mediaman can’t"
    " tell whether it is the same server, so it deletes nothing. Save your libraries again to"
    " carry on.",
    "silent": "mediaman can’t tell which Plex server this is, so it deletes nothing.",
}


def store_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Save one unsealed setting; joins the caller's transaction."""
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (key, value, now_iso()),
    )


def _raw(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def server_of(plex: object) -> str:
    """The machine identifier the server *plex* is connected to answers with now. Asked afresh,
    as a client is kept from pass to pass while another server may take its address. Empty where
    it gives none."""
    try:
        found = plex.server.identity().machineIdentifier  # type: ignore[attr-defined]
    except Exception as exc:  # rationale: Plex's client raises many types.
        logger.debug("setup.plex_identity_unread error=%s", type(exc).__name__)
        return ""
    return found if isinstance(found, str) else ""


def server_at(url: str) -> str:
    """The machine identifier of the Plex server at *url*, asked without a token; empty where
    it gives none."""
    try:
        answer = SafeHTTPClient().get(
            f"{url.rstrip('/')}/identity", retry=False, max_bytes=64 * 1024
        )
        found = ET.fromstring(answer.content).get("machineIdentifier")
    except Exception as exc:  # rationale: whatever fails, the server is not told apart.
        logger.debug("setup.plex_identity_unread error=%s", type(exc).__name__)
        return ""
    return found or ""


def keeps_libraries(conn: sqlite3.Connection) -> bool:
    """Whether anything is kept by library id."""
    if get_setting(conn, "plex_libraries", default=[]):
        return True
    if get_setting(conn, "disk_thresholds", default={}):
        return True
    return conn.execute("SELECT 1 FROM engine_library_settings LIMIT 1").fetchone() is not None


def knows_server(conn: sqlite3.Connection) -> bool:
    return bool(get_string_setting(conn, _SERVER_KEY))


def is_known_server(conn: sqlite3.Connection, server_id: str) -> bool:
    """Whether what is kept by library id is of the server that says it is *server_id* (empty
    where it said nothing), so that it may be read and deleted by.

    Where no server is noted, the first to answer is taken for it and noted, unless the saved
    address has changed since: then which server it was cannot be told. With nothing kept by
    library id, any server is taken. Why one is not known is kept for an admin.
    """
    noted = get_string_setting(conn, _SERVER_KEY)
    kept = keeps_libraries(conn)
    before = _raw(conn, ADDRESS_KEY)
    moved = not noted and before is not None and before != get_string_setting(conn, "plex_url")
    if not server_id:
        if not (kept and (noted or moved)):
            return True
        note_silent(conn)
        return False
    if kept and (moved or (noted and noted != server_id)):
        why = "moved" if moved else "other"
        if _raw(conn, _TROUBLE_KEY) != why:
            with write_transaction(conn):
                store_setting(conn, _TROUBLE_KEY, why)
            logger.warning("setup.plex_server_%s: %s", why, _TROUBLE[why])
        return False
    if noted != server_id:
        note_server(conn, server_id)
    elif _raw(conn, _TROUBLE_KEY) is not None:
        with write_transaction(conn):
            # What the person was told goes too: another server met later is news again.
            conn.execute("DELETE FROM settings WHERE key IN (?, ?)", (_TROUBLE_KEY, _TOLD_KEY))
    return True


def note_server(conn: sqlite3.Connection, server_id: str) -> None:
    """Take *server_id* for the server the libraries are of; joins the caller's transaction.

    What was read of a server before it says nothing of this one, and its reading is owed. The
    person's own choices are not touched here.
    """
    with write_transaction(conn):
        before = _raw(conn, ADDRESS_KEY)
        replaced = knows_server(conn) or before not in (None, get_string_setting(conn, "plex_url"))
        conn.execute(
            "DELETE FROM settings WHERE key IN (?, ?, ?)", (ADDRESS_KEY, _TROUBLE_KEY, _TOLD_KEY)
        )
        store_setting(conn, _SERVER_KEY, server_id)
        if not replaced:
            return
        conn.execute(
            "DELETE FROM settings WHERE key IN ('setup_plex_locations', 'setup_read_libraries')"
        )
        # An empty note, not none: titles stored under the same ids are the other server's.
        store_setting(conn, "setup_synced_plex_libraries", "[]")
        if get_string_setting(conn, SOURCE_KEY) == "plex":
            store_setting(conn, SOURCE_KEY, PENDING)


def lose_track(conn: sqlite3.Connection) -> None:
    """Give up telling which server the saved address was: it is being replaced, none was noted
    and it does not answer."""
    if not knows_server(conn) and keeps_libraries(conn):
        with write_transaction(conn):
            store_setting(conn, ADDRESS_KEY, "?")


def note_silent(conn: sqlite3.Connection) -> None:
    """Tell the admin which server answers cannot be told, unless more is already known."""
    if _raw(conn, _TROUBLE_KEY) is None:
        with write_transaction(conn):
            store_setting(conn, _TROUBLE_KEY, "silent")


def trouble(conn: sqlite3.Connection) -> str | None:
    """What an admin is told of the Plex server; None while it is the known one."""
    return _TROUBLE.get(_raw(conn, _TROUBLE_KEY) or "")


def is_another(conn: sqlite3.Connection) -> bool:
    """Whether what is kept by library id may be another server's than the one that answers."""
    return _raw(conn, _TROUBLE_KEY) in ("other", "moved")


def tell_once(conn: sqlite3.Connection, server_id: str) -> bool:
    """Whether the person has yet to be told that *server_id* is another server; from now on
    they have been."""
    if _raw(conn, _TOLD_KEY) == server_id:
        return False
    with write_transaction(conn):
        store_setting(conn, _TOLD_KEY, server_id)
    return True


def last_answered(conn: sqlite3.Connection) -> datetime | None:
    """When Plex last answered, or None where that was never kept."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_ANSWERED_KEY,)).fetchone()
    return None if row is None else parse_iso_utc(str(row[0]))


def note_answered(conn: sqlite3.Connection) -> None:
    """Keep that Plex has just answered."""
    now = now_utc()
    before = last_answered(conn)
    if before is None or not timedelta(0) <= now - before < _ANSWERED_EVERY:
        note_in_passing(conn, _ANSWERED_KEY, now.isoformat())
