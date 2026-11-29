"""Tickets that let a TV, which has no session, read one stream.

A ticket is a random token in the stream's address. Only its hash is kept, in memory, bound to
the stream, its user and the session that started it. A Cast's ticket is kept in the database
as well, with what its stream was started with, so that a restart of mediaman can start the
stream again when the TV next reads it.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from mediaman.db import get_db

TICKET_SECONDS = 6 * 3600.0

_TICKET_RE = re.compile(r"[A-Za-z0-9_-]{43}")

_SCHEMA = (
    """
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
    boot TEXT NOT NULL
)
""",
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_session ON cast_tickets (session_hash)",
    "CREATE INDEX IF NOT EXISTS idx_cast_tickets_expires ON cast_tickets (expires_at)",
)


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
        self._tickets: dict[str, Ticket] = {}
        # Tells a ticket kept by an earlier run of mediaman from one this run dropped.
        self._boot = secrets.token_hex(8)

    def _conn(self) -> sqlite3.Connection | None:
        if self._db is None:
            return None
        conn = self._db()
        for statement in _SCHEMA:
            conn.execute(statement)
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

        One with a *recipe* is kept in the database too.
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
        conn = self._conn()
        if conn is not None:
            with conn:
                conn.executemany(
                    "DELETE FROM cast_tickets WHERE token_hash = ?", [(k,) for k in ended]
                )
                conn.execute("DELETE FROM cast_tickets WHERE expires_at <= ?", (self._wall(),))
                if recipe is not None:
                    conn.execute(
                        "INSERT INTO cast_tickets (token_hash, username, session_hash,"
                        " expires_at, rating_key, quality, audio, subtitle, boot)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            _hash(token),
                            user,
                            session_hash,
                            self._wall() + TICKET_SECONDS,
                            recipe.rating_key,
                            recipe.quality,
                            recipe.audio,
                            recipe.subtitle,
                            self._boot,
                        ),
                    )
        return token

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

    def restore(self, token: str, ticket: Ticket) -> None:
        """Hold the kept ticket *token* again, for the stream started again in its place."""
        with self._lock:
            self._tickets[_hash(token)] = ticket
        conn = self._conn()
        if conn is not None:
            with conn:
                conn.execute(
                    "UPDATE cast_tickets SET boot = ? WHERE token_hash = ?",
                    (self._boot, _hash(token)),
                )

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

    def drop(self, token: str) -> None:
        with self._lock:
            self._tickets.pop(_hash(token), None)
        conn = self._conn()
        if conn is not None:
            with conn:
                conn.execute("DELETE FROM cast_tickets WHERE token_hash = ?", (_hash(token),))

    def drop_stream(self, stream_id: str, user: str) -> None:
        """Forget *user*'s tickets for *stream_id*, so that a restart starts none of them again."""
        with self._lock:
            keys = [
                key
                for key, t in self._tickets.items()
                if t.stream_id == stream_id and t.user == user
            ]
            for key in keys:
                del self._tickets[key]
        conn = self._conn() if keys else None
        if conn is not None:
            with conn:
                conn.executemany(
                    "DELETE FROM cast_tickets WHERE token_hash = ?", [(k,) for k in keys]
                )


_store = TicketStore(db=get_db)


def get_ticket_store() -> TicketStore:
    return _store
