"""Plex's trash: mediaman turns Plex's own emptying off and empties it itself, where nothing a
title needs can be lost with it.

A library is due, under ``disks:trash:<section>`` of ``engine_meta``, after a scan mediaman sent
for it, a folder left out of it, or a file that replaced or moved another.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from plexapi.exceptions import NotFound

from mediaman.domain.engine import state
from mediaman.domain.engine.importing.plex_scan import PLEX_ERRORS, read_sections, section_for
from mediaman.domain.engine.library import places, plex_paths, presence
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso, now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

_DUE = "disks:trash:"
# Plex's own emptying was turned off once.
_OFF = "disks:trash_off"
# When the last scan that made a library due was sent.
_SCANS = "disks:trash_scans"
# A scan sent this lately may not have been looked at yet.
_SETTLING = timedelta(minutes=1)

_ASK_AGAIN = timedelta(days=1)

# When Plex was last asked to look for the new file of an item that does not show it.
_asked: dict[tuple[str, str], datetime] = {}


def mark(conn: sqlite3.Connection, section: str) -> None:
    """Have the trash of the library *section* emptied when it may be."""
    _note(conn, section, {})


def expect(conn: sqlite3.Connection, section: str, key: str, path: str) -> None:
    """``mark``, but not before Plex's item *key* shows the file at *path*, as mediaman names
    it. Part of the caller's transaction where it has one."""
    _note(conn, section, {key: path})


def look(conn: sqlite3.Connection, plex: PlexClient) -> None:
    """Turn Plex's automatic emptying off as disks come to be shared, and empty the trash of one
    library that is due. To be called outside a write transaction."""
    if _get(conn, _OFF) is None:
        if places.is_shared(conn) and plex.trash_stays():
            _put(conn, _OFF, "1")
    else:
        _mark_scanned(conn, plex)
    due = conn.execute(
        "SELECT key, value FROM engine_meta WHERE substr(key, 1, ?) = ? ORDER BY key",
        (len(_DUE), _DUE),
    ).fetchall()
    if not due or not _may_empty(conn):
        return
    for meta_key, value in due:
        section = meta_key.removeprefix(_DUE)
        try:
            if plex.scanning(section) or not _shown(conn, plex, section, json.loads(value)):
                continue
            plex.empty_trash(section)
        except NotFound:
            pass  # Plex has the library no more: nothing to empty.
        except PLEX_ERRORS as exc:
            logger.warning("trash of Plex library %s not emptied: %s", section, type(exc).__name__)
            continue
        with write_transaction(conn):
            # One that came due again meanwhile stays.
            conn.execute("DELETE FROM engine_meta WHERE key = ? AND value = ?", (meta_key, value))
        return


def _note(conn: sqlite3.Connection, section: str, items: dict[str, str]) -> None:
    with write_transaction(conn):
        kept = json.loads(_get(conn, _DUE + section) or '{"n": 0, "items": {}}')
        # The count tells one that came due again from the one being emptied.
        kept = {"n": kept["n"] + 1, "items": kept["items"] | items}
        _put(conn, _DUE + section, json.dumps(kept))


def _get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def _put(conn: sqlite3.Connection, key: str, value: str) -> None:
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def _mark_scanned(conn: sqlite3.Connection, plex: PlexClient) -> None:
    """Make due each library mediaman has had scanned since the last look, as it does after a
    file is deleted."""
    since = _get(conn, _SCANS) or ""
    sent = conn.execute(
        "SELECT section_id, folder, sent_at FROM engine_plex_scans"
        " WHERE state = 'sent' AND sent_at > ? ORDER BY sent_at",
        (since,),
    ).fetchall()
    if not sent:
        return
    try:
        sections = read_sections(plex)
    except PLEX_ERRORS as exc:
        logger.warning("plex not asked for its libraries: %s", type(exc).__name__)
        return
    with write_transaction(conn):
        for row in sent:
            if section := row["section_id"] or section_for(sections, row["folder"]):
                mark(conn, section)
        _put(conn, _SCANS, sent[-1]["sent_at"])


def _may_empty(conn: sqlite3.Connection) -> bool:
    """Whether every disk in use is there and well, nothing is half moved and Plex has been
    told of everything."""
    if conn.execute(
        "SELECT 1 FROM engine_moves WHERE state IN ('copied', 'switched')"
        " UNION ALL SELECT 1 FROM engine_plex_scans WHERE state IN ('planned', 'sending')"
    ).fetchone():
        return False
    last = conn.execute(
        "SELECT MAX(sent_at) FROM engine_plex_scans WHERE state = 'sent'"
    ).fetchone()[0]
    at = parse_iso_utc(last)
    if at is not None and now_utc() - at < _SETTLING:
        return False
    # A folder with no disk yet is one that was away when the disks were read.
    used = {
        row["path"]: row["bad_since"]
        for row in conn.execute(
            "SELECT r.path, d.bad_since FROM engine_root_folders r"
            " LEFT JOIN engine_disks d ON d.id = r.disk_id"
            " WHERE d.id IS NULL OR d.state IN ('in_use', 'emptying')"
            " OR (d.state = 'adding' AND r.plex_path IS NOT NULL)"
        )
    }
    return not any(used.values()) and not used.keys() & set(presence.away(conn))


def _shown(
    conn: sqlite3.Connection, plex: PlexClient, section: str, due: dict[str, dict[str, str]]
) -> bool:
    """Whether each item that was to show a new file does; one whose file is gone again, or that
    Plex has no more, has nothing to wait for, nor has one whose new file Plex made another title
    of. Plex is asked daily to look for one not shown."""
    to_plex = plex_paths.ToPlex(lambda: conn)
    shown = True
    for key, path in due["items"].items():
        if not os.path.lexists(path):
            continue
        files = plex.files_of(key)
        names = {path, to_plex.map(path)}
        if not files or any(f.path in names and f.there for f in files):
            continue
        # The keys that wait for this file are all its own: the other episodes it holds.
        own = {other for other, its in due["items"].items() if its == path}
        if _second_title(conn, plex, section, key, own, to_plex.map(path), names):
            continue
        shown = False
        asked = _asked.get((section, key))
        if asked is None:
            logger.warning(
                "trash of Plex library %s not emptied: it does not show %s yet", section, path
            )
        if asked is None or now_utc() - asked >= _ASK_AGAIN:
            _asked[section, key] = now_utc()
            state.plan_scan(conn, section, to_plex.map(os.path.dirname(path)), now_iso())
    return shown


def _second_title(
    conn: sqlite3.Connection,
    plex: PlexClient,
    section: str,
    key: str,
    own: set[str],
    path: str,
    names: set[str],
) -> bool:
    """Whether Plex lists the new file at *path* under another title than *key*, as it does for
    one matched by hand. That one is joined to *key*, which keeps its match and history. Where
    it holds other files too, or Plex will not join it, *key* is not waited for any more."""
    movie = conn.execute(
        "SELECT 1 FROM media_items WHERE media_type = 'movie' AND plex_rating_key = ?", (key,)
    ).fetchone()
    found = plex.items_of_file(section, path, shows=movie is None)
    others = [other for other, _ in found if other not in own]
    if not others:
        return False
    # Two episodes of one file are two titles, and a title with other files is not this one.
    if len(others) == 1 and all(f.path in names for f in plex.files_of(others[0])):
        try:
            plex.join(key, others[0])
        except PLEX_ERRORS as exc:
            logger.warning("plex title %s not joined: %s", key, type(exc).__name__)
        if any(f.path in names and f.there for f in plex.files_of(key)):
            return True
    logger.warning("plex has %s as another title, which is not joined to the first", path)
    return True
