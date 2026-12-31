"""What the disks need each minute, as one scheduler job.

With one disk in use and none being added it only looks at that disk: Plex is not asked and no
other file is read.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from mediaman.domain.disks import (
    absence,
    adding,
    emptying,
    faults,
    measuring,
    moves,
    plex_folders,
    trash,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.library import places
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.mail import disks as mail
from mediaman.platform.db import close_db, get_db
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.engine.clients.nzbget import NzbgetClient
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

# While a disk's speed is measured, Plex is asked who watches this often at most.
_ASK_WATCHING_EVERY = 15.0

_stopping = threading.Event()
_mover: threading.Thread | None = None


def start() -> None:
    _stopping.clear()


def stop(timeout: float = 5.0) -> None:
    """Have a copy or a measurement under way end; a move goes on from its step at the next
    start."""
    _stopping.set()
    if _mover is not None:
        _mover.join(timeout)


def run(conn: sqlite3.Connection, secret_key: str) -> None:
    """Look after the disks once. A part that fails is logged and holds up none after it."""
    if engine_mode() != "on":
        return
    now = now_utc()
    quiet = _quiet(conn)
    plex = None if quiet else _plex(conn, secret_key)
    _part(conn, "absence", lambda: absence.look(conn, plex, now, secret_key=secret_key))
    _part(conn, "mails", lambda: mail.forget(conn))
    if quiet:
        # A failing disk is tested whatever their number; and once mediaman has turned Plex's own
        # emptying off, it goes on emptying.
        _part(conn, "faults", lambda: faults.look(conn))
        if _empties_trash(conn) and (plex := _plex(conn, secret_key)) is not None:
            _part(conn, "trash", lambda: trash.look(conn, plex))
        return
    if plex is not None:
        _part(conn, "plex_folders", lambda: plex_folders.settle(conn, plex))
    _part(
        conn,
        "adding",
        lambda: adding.carry_on(
            conn, plex, _nzbget(conn, secret_key), stop=_stopping.is_set, now=now
        ),
    )
    _part(conn, "sizes", lambda: measuring.note_sizes(conn))
    _part(conn, "measuring", lambda: _measure(conn, secret_key))
    _part(conn, "planning", lambda: _plan(conn))
    _part(conn, "moves", lambda: _move(secret_key))
    _part(conn, "emptying", lambda: emptying.carry_on(conn, secret_key, now=now))
    _part(conn, "faults", lambda: faults.look(conn))
    if plex is not None:
        _part(conn, "trash", lambda: trash.look(conn, plex))


def _part(conn: sqlite3.Connection, name: str, work: Callable[[], object]) -> None:
    if _stopping.is_set():
        return
    try:
        work()
    except Exception:  # rationale: one part that fails must not hold up the rest
        logger.exception("disks.tick_failed part=%s", name)
        if conn.in_transaction:
            conn.rollback()


def _quiet(conn: sqlite3.Connection) -> bool:
    """Whether there is at most one disk, it is in use and nothing is being set up on it."""
    disks = conn.execute("SELECT state, shared, setup FROM engine_disks").fetchall()
    if len(disks) > 1:
        return False
    for disk in disks:
        steps = json.loads(disk["setup"]) if disk["setup"] else {}
        if disk["state"] != "in_use" or (steps and not disk["shared"]):
            return False
        if any(step["state"] != "done" for step in steps.values()):
            return False
    return True


def _empties_trash(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("SELECT 1 FROM engine_meta WHERE key = 'disks:trash_off'").fetchone()
        is not None
    )


def _plex(conn: sqlite3.Connection, secret_key: str) -> PlexClient | None:
    try:
        return build_plex_from_db(conn, secret_key)
    except Exception:
        logger.warning("disks.plex_unavailable", exc_info=True)
        return None


def _nzbget(conn: sqlite3.Connection, secret_key: str) -> NzbgetClient | None:
    """NZBGet where it is set up. One that cannot be opened raises: it is not the same as none."""
    # Imported where used: it loads the download engine.
    from mediaman.domain.engine.live.config import build_download_setup

    setup = build_download_setup(conn, secret_key)
    return None if setup is None else setup.client


def _measure(conn: sqlite3.Connection, secret_key: str) -> None:
    disk = measuring.due(conn, now_utc())
    if disk is None:
        return
    asked_at = float("-inf")
    watched = False

    def stop() -> bool:
        nonlocal asked_at, watched
        if _stopping.is_set():
            return True
        if time.monotonic() - asked_at >= _ASK_WATCHING_EVERY:
            asked_at = time.monotonic()
            playing = playing_now(conn, lambda: plex_sessions(conn, secret_key))
            watched = not playing.readable or bool(playing.own or playing.sessions)
        return watched

    measuring.run(conn, disk, stop=stop)


def _moving() -> bool:
    return _mover is not None and _mover.is_alive()


def _plan(conn: sqlite3.Connection) -> None:
    """Queue a move off the fastest disk when none is under way; an emptying goes first."""
    if not _moving() and not places.disks(conn, "emptying"):
        moves.plan_for_speed(conn)


def _move(secret_key: str) -> None:
    """Have one move carried on, on a thread of its own: a copy takes hours."""
    global _mover
    if _moving():
        return
    _mover = threading.Thread(target=_carry_move, args=(secret_key,), name="disk-mover")
    _mover.daemon = True
    _mover.start()


def _carry_move(secret_key: str) -> None:
    try:
        conn = get_db()
        moves.run_one(
            conn,
            _plex(conn, secret_key),
            stop=_stopping.is_set,
            read_sessions=lambda: plex_sessions(conn, secret_key),
        )
    except Exception:  # rationale: the next minute starts another
        logger.exception("disks.move_failed")
    finally:
        close_db()
