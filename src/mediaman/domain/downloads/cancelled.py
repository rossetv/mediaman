"""Who cancelled what, for Activity: noted in the audit log as the press is made. The log is
append-only, so a request brought back is a row of its own that hides what was said before it.

A title's part is named ``tmdb:ID`` for an admin's line, ``USER_ID:KIND:ID`` for the line of a
person whose request was cancelled, and ``KIND:ID`` where it was brought back, each with ``:sN``
where it is of one season.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Collection

from mediaman.domain.downloads.requested import TO_COME
from mediaman.domain.engine.api import Engine, EngineError, TitleKey, TitleState, TitleStatus
from mediaman.shared.audit import log_audit

logger = logging.getLogger(__name__)

CANCELLED = "download_cancelled"
YOURS = "request_cancelled"
RESTORED = "request_restored"
#: How the line of a cancelled copy starts, which is no cancel of the title itself.
OF_A_COPY = "Cancelled a new copy of "


def note(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    actor: str,
    seasons: Collection[int] | None = None,
    *,
    via: str = "web",
    copy: bool = False,
    own: bool = False,
) -> None:
    """Note that *actor* has just cancelled the title, or these *seasons* of it, and tell each
    other person whose open request that ended; nobody is told of a *copy* fetched by itself, nor
    of *actor*'s *own* request taken back. An error is logged, never raised, as the cancel
    stands."""
    try:
        known = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        title = known.name if known else f"TMDB {key.tmdb_id}"
        start = OF_A_COPY if copy else "Cancelled "
        detail = f"{start}'{title}' by {actor} via {via}"
        told = [] if copy or own else _waiting(conn, engine, key, actor, seasons)
        with conn:
            for part in _parts(seasons):
                log_audit(conn, f"tmdb:{key.tmdb_id}{part}", CANCELLED, detail, actor=actor)
            for user_id, theirs in told:
                for part in _parts(theirs):
                    of = f"{user_id}:{key.kind}:{key.tmdb_id}{part}"
                    log_audit(conn, of, YOURS, detail, actor=actor)
    except (EngineError, sqlite3.Error):
        logger.exception("The cancel of %s by %s could not be noted", key, actor)


def restored(
    conn: sqlite3.Connection, kind: str, tmdb_id: int, seasons: Collection[int] | None
) -> None:
    """The title, or these *seasons* of it, is wanted again. Does not commit."""
    told = conn.execute(
        "SELECT 1 FROM audit_log WHERE action = ? AND media_item_id LIKE ?",
        (YOURS, f"%:{kind}:{tmdb_id}%"),
    ).fetchone()
    if told is not None:
        for part in _parts(seasons):
            of = f"{kind}:{tmdb_id}{part}"
            log_audit(conn, of, RESTORED, "Brought back a cancelled request")


def _parts(seasons: Collection[int] | None) -> list[str]:
    return [""] if seasons is None else [f":s{n}" for n in sorted(seasons)]


def _waiting(
    conn: sqlite3.Connection,
    engine: Engine,
    key: TitleKey,
    actor: str,
    pressed: Collection[int] | None,
) -> list[tuple[int, list[int] | None]]:
    """Who, besides *actor* and the admins, had an open request of what has just been cancelled
    and had not got it all, each with the seasons of it: None for the title as a whole."""
    asked: dict[int, set[int]] = {}
    for user_id, seasons in conn.execute(
        "SELECT a.user_id, a.seasons FROM asks a JOIN admin_users u ON u.id = a.user_id"
        " JOIN user_download_requests r ON r.user_id = a.user_id"
        " AND r.media_type = a.media_type AND r.tmdb_id = a.tmdb_id AND r.done_at IS NULL"
        " WHERE a.media_type = ? AND a.tmdb_id = ? AND a.ended_at IS NULL"
        " AND a.asked_at >= r.requested_at AND u.role != 'admin' AND u.username != ?",
        (key.kind, key.tmdb_id, actor),
    ):
        asked.setdefault(user_id, set()).update(json.loads(seasons))
    if not asked:
        return []
    found = engine.states([key]).get(key)
    out: list[tuple[int, list[int] | None]] = []
    for user_id, theirs in asked.items():
        ended = _ended(key, found, theirs, pressed)
        if ended != []:
            out.append((user_id, ended))
    return out


def _ended(
    key: TitleKey,
    found: TitleState | None,
    asked: set[int],
    pressed: Collection[int] | None,
) -> list[int] | None:
    """The seasons of *asked* that the cancel of *pressed* ended before they were all in: None
    for the title as a whole, none of them when empty."""
    if key.kind == "movie":
        return [] if found and found.status is TitleStatus.IN_LIBRARY else None

    def theirs(number: int) -> bool:
        named = number in asked or (TO_COME in asked and number > 0)
        return named and (pressed is None or number in pressed)

    if found is None or not found.seasons:
        return None if pressed is None else sorted(filter(theirs, pressed))
    short = sorted(s.number for s in found.seasons if theirs(s.number) and s.with_file < s.episodes)
    # One who asked for the whole show, all of it cancelled, has no season to be told of.
    return None if short and pressed is None and TO_COME in asked else short
