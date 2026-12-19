"""Tickets that let a TV, which has no session, read one stream.

A ticket is a random token in the stream's address. Only its hash is kept, in memory, bound to
the stream, its user and the session that started it. A Cast's ticket is kept in the database
as well, with what its stream was started with, so that a restart of mediaman can start the
stream again when the TV next reads it.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from mediaman.platform.db import get_db

logger = logging.getLogger(__name__)

TICKET_SECONDS = 6 * 3600.0

_TICKET_RE = re.compile(r"[A-Za-z0-9_-]{43}")

_TABLE = """
CREATE TABLE IF NOT EXISTS cast_tickets (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    session_hash TEXT NOT NULL,
    session_ends REAL,
    expires_at REAL NOT NULL,
    rating_key TEXT NOT NULL,
    quality TEXT NOT NULL,
    audio TEXT,
    subtitle TEXT,
    boot TEXT NOT NULL,
    stream_id TEXT
)
"""

# Each after the table, and after a table made before ``stream_id`` was has it added.
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_session ON cast_tickets (session_hash)",
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_expires ON cast_tickets (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_title ON cast_tickets (username, rating_key)",
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_stream ON cast_tickets (stream_id)",
)


# Connections remembered as set up at most: setting one up again costs a few statements.
_READY_HELD = 32


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Ticket:
    stream_id: str
    user: str
    #: Hash of the session that started the stream, as the sessions table keys it, or of the
    #: token of the paired TV it was started for, as the TVs table does.
    session_hash: str
    expires: float
    #: Whether the stream is the ticket's alone, as a Cast's is: its reaper ends it with the
    #: ticket, so a read of a ticket that ran out ends it at once. A player's stream that an
    #: AirPlay TV reads lives on without its ticket.
    holds_stream: bool = True
    #: When the session runs out, as a Unix time, once it has been read: a session that is gone
    #: before then was ended, and one gone after it only ran out.
    session_ends: float | None = None


@dataclass(frozen=True)
class Recipe:
    """What a Cast's stream was started with, to start it again with after a restart."""

    rating_key: str
    quality: str
    audio: str | None
    subtitle: str | None


class TicketStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        db: Callable[[], sqlite3.Connection] | None = None,
    ) -> None:
        self._clock = clock
        self._wall = wall
        self._db = db
        self._lock = threading.Lock()
        # Keeps the database in step with what is held, as ``_lock`` does memory, so that a write
        # to a busy database holds up the other writes and never a read.
        self._writing = threading.Lock()
        self._tickets: dict[str, Ticket] = {}
        # Tells a ticket kept by an earlier run of mediaman from one this run dropped.
        self._boot = secrets.token_hex(8)
        # Connections the table is known to be set up on, by ``id``. Each is held, so that its
        # ``id`` is not given to another while it is here.
        self._ready: dict[int, sqlite3.Connection] = {}

    def _conn(self) -> sqlite3.Connection | None:
        if self._db is None:
            return None
        conn = self._db()
        if self._ready.get(id(conn)) is not conn:
            conn.execute(_TABLE)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(cast_tickets)")}
            if "stream_id" not in columns:
                conn.execute("ALTER TABLE cast_tickets ADD COLUMN stream_id TEXT")
            for statement in _INDEXES:
                conn.execute(statement)
            conn.commit()
            if len(self._ready) >= _READY_HELD:
                self._ready.clear()
            self._ready[id(conn)] = conn
        return conn

    def issue(
        self,
        stream_id: str,
        user: str,
        session_hash: str,
        *,
        live: Callable[[Ticket], bool],
        holds_stream: bool = True,
        recipe: Recipe | None = None,
    ) -> str:
        """Return a new ticket for *stream_id*, forgetting those that ran out or are not *live*.

        One with a *recipe* is kept in the database too, in place of the user's kept ones of the
        same title; a database error then raises, and no ticket is given. Without one, the
        database is only tidied, and an error there is let be.
        """
        token = secrets.token_urlsafe(32)
        expires = self._clock() + TICKET_SECONDS
        ticket = Ticket(stream_id, user, session_hash, expires, holds_stream)
        with self._lock:
            held = list(self._tickets.items())
        ended = [key for key, t in held if self.expired(t) or not live(t)]
        with self._lock:
            for key in ended:
                self._tickets.pop(key, None)
            self._tickets[_hash(token)] = ticket
        try:
            self._keep(token, ticket, ended, recipe)
        except sqlite3.Error:
            if recipe is not None:
                with self._lock:
                    self._tickets.pop(_hash(token), None)
                raise
            logger.warning("cast: tickets that ended could not be forgotten", exc_info=True)
        return token

    def _keep(self, token: str, ticket: Ticket, ended: list[str], recipe: Recipe | None) -> None:
        conn = self._conn()
        if conn is None:
            return
        with conn:
            conn.executemany("DELETE FROM cast_tickets WHERE token_hash = ?", [(k,) for k in ended])
            conn.execute("DELETE FROM cast_tickets WHERE expires_at <= ?", (self._wall(),))
            if recipe is None:
                return
            # A later Cast of the title replaces the stream an earlier one would start again.
            conn.execute(
                "DELETE FROM cast_tickets WHERE username = ? AND rating_key = ?",
                (ticket.user, recipe.rating_key),
            )
            conn.execute(
                "INSERT INTO cast_tickets (token_hash, username, session_hash,"
                " expires_at, rating_key, quality, audio, subtitle, boot, stream_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _hash(token),
                    ticket.user,
                    ticket.session_hash,
                    self._wall() + TICKET_SECONDS,
                    recipe.rating_key,
                    recipe.quality,
                    recipe.audio,
                    recipe.subtitle,
                    self._boot,
                    ticket.stream_id,
                ),
            )

    def read(self, token: str) -> Ticket | None:
        """The ticket *token* stands for, or None.

        One that ran out is handed back too, so that the caller can end a stream it holds.
        """
        if not _TICKET_RE.fullmatch(token):
            return None
        with self._lock:
            return self._tickets.get(_hash(token))

    def kept(self, token: str) -> tuple[Ticket, Recipe] | None:
        """The Cast's ticket *token* stands for as an earlier run of mediaman kept it, with what
        its stream was started with; None where there is none, or it ran out.

        Its stream is not known: ``restore`` takes the one started again.
        """
        conn = self._conn() if _TICKET_RE.fullmatch(token) else None
        if conn is None:
            return None
        row = conn.execute(
            "SELECT * FROM cast_tickets WHERE token_hash = ? AND boot != ?",
            (_hash(token), self._boot),
        ).fetchone()
        if row is None:
            return None
        left = row["expires_at"] - self._wall()
        if left <= 0:
            return None
        ticket = Ticket(
            "",
            row["username"],
            row["session_hash"],
            self._clock() + left,
            session_ends=row["session_ends"],
        )
        return ticket, Recipe(row["rating_key"], row["quality"], row["audio"], row["subtitle"])

    def restore(self, token: str, ticket: Ticket) -> bool:
        """Hold the kept ticket *token* again, for the stream started again in its place; False,
        holding nothing, where it was dropped meanwhile."""
        with self._writing:
            conn = self._conn()
            if conn is not None:
                with conn:
                    kept = conn.execute(
                        "UPDATE cast_tickets SET boot = ? WHERE token_hash = ?",
                        (self._boot, _hash(token)),
                    ).rowcount
                if not kept:
                    return False
            with self._lock:
                self._tickets[_hash(token)] = ticket
        return True

    def expired(self, ticket: Ticket) -> bool:
        return self._clock() >= ticket.expires

    def move(self, session_hash: str, new_session_hash: str) -> None:
        """Hand the tickets of the session *session_hash* to the one that replaces it."""
        with self._lock:
            for key, ticket in self._tickets.items():
                if ticket.session_hash == session_hash:
                    self._tickets[key] = replace(
                        ticket, session_hash=new_session_hash, session_ends=None
                    )
        conn = self._conn()
        if conn is not None:
            with conn:
                conn.execute(
                    "UPDATE cast_tickets SET session_hash = ?, session_ends = NULL"
                    " WHERE session_hash = ?",
                    (new_session_hash, session_hash),
                )

    def note_session_ends(self, session_hash: str, ends: float | None) -> None:
        """Remember when the session *session_hash* runs out, as its row says now."""
        with self._lock:
            keys = [
                key
                for key, t in self._tickets.items()
                if t.session_hash == session_hash and t.session_ends != ends
            ]
            for key in keys:
                self._tickets[key] = replace(self._tickets[key], session_ends=ends)
        conn = self._conn() if keys else None
        if conn is not None:
            with conn:
                conn.execute(
                    "UPDATE cast_tickets SET session_ends = ? WHERE session_hash = ?",
                    (ends, session_hash),
                )

    def _drop(self, held: Callable[[str, Ticket], bool], where: str, args: tuple[str, ...]) -> None:
        """Forget the tickets *held* picks, by their hash and themselves, and the kept ones
        *where* picks.

        A ticket being started again meanwhile is not held after it was dropped. A database
        error is let be, as what is held is forgotten all the same: the streams end, and a
        restart checks the sessions again before starting one.
        """
        with self._writing:
            with self._lock:
                for key in [key for key, t in self._tickets.items() if held(key, t)]:
                    del self._tickets[key]
            try:
                conn = self._conn()
                if conn is not None:
                    with conn:
                        conn.execute(f"DELETE FROM cast_tickets WHERE {where}", args)
            except sqlite3.Error:
                logger.warning("cast: kept tickets could not be forgotten", exc_info=True)

    def drop(self, token: str) -> None:
        dropped = _hash(token)
        self._drop(lambda key, t: key == dropped, "token_hash = ?", (dropped,))

    def drop_session(self, session_hash: str) -> None:
        """Forget the tickets of the session *session_hash*, which was ended."""
        self._drop(
            lambda key, t: t.session_hash == session_hash, "session_hash = ?", (session_hash,)
        )

    def drop_user(self, user: str) -> None:
        """Forget every ticket of *user*, whose sessions were all ended."""
        self._drop(lambda key, t: t.user == user, "username = ?", (user,))

    def drop_stream(self, stream_id: str, user: str) -> list[str]:
        """Forget *user*'s tickets for *stream_id*, so that a restart starts none of them again.

        Return the streams those of them started again after a restart play, in its place.
        A database error is let be, so that the stop goes on: those held are forgotten all
        the same.
        """
        with self._writing:
            conn: sqlite3.Connection | None = None
            kept: set[str] = set()
            try:
                conn = self._conn()
                if conn is not None:
                    kept = {
                        row[0]
                        for row in conn.execute(
                            "SELECT token_hash FROM cast_tickets"
                            " WHERE stream_id = ? AND username = ?",
                            (stream_id, user),
                        )
                    }
            except sqlite3.Error:
                logger.warning("cast: kept tickets of a stopped stream could not be read")
                conn = None
            with self._lock:
                keys = [
                    key
                    for key, t in self._tickets.items()
                    if t.user == user and (t.stream_id == stream_id or key in kept)
                ]
                dropped = [self._tickets.pop(key) for key in keys]
            try:
                if conn is not None:
                    with conn:
                        conn.executemany(
                            "DELETE FROM cast_tickets WHERE token_hash = ?", [(k,) for k in keys]
                        )
                        conn.execute(
                            "DELETE FROM cast_tickets WHERE stream_id = ? AND username = ?",
                            (stream_id, user),
                        )
            except sqlite3.Error:
                logger.warning("cast: kept tickets of a stopped stream could not be forgotten")
        return [t.stream_id for t in dropped if t.stream_id != stream_id]


_store = TicketStore(db=get_db)


def get_ticket_store() -> TicketStore:
    return _store
