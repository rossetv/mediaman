"""Which downloads a person asked for, so the top bar shows each person only their own.

A request stays open while its title downloads or is looked for. Once the strip no longer lists
the title as on its way, the request is done: what downloads of it after that, such as an upgrade
the engine makes by itself, is nobody's. What only mediaman's own care searches for is never asked
for by anybody, so it is nobody's either.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta

from mediaman.domain.downloads.strip import StripItem
from mediaman.domain.library.activity.last_active import mark_active
from mediaman.platform.db.connection import write_transaction
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

# The engine takes a while to list what was just asked for: a request is not done before.
LISTED_WITHIN = timedelta(minutes=15)
# How long a finished request is kept, so what is ready can still be told as the asker's.
DONE_KEPT = timedelta(hours=24)
# Among a show's seasons: those yet to come. An ask or a claim holding it is of the whole show,
# a claim but for the seasons it marks as spared (see _spared).
TO_COME = -1
_WHOLE = frozenset({TO_COME})


def _type_of(item: StripItem) -> str:
    return "movie" if item.kind == "movie" else "tv"


def record(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    *,
    started: bool = False,
    seasons: frozenset[int] | None = None,
    asked_for: frozenset[int] | None = None,
    copy_of: frozenset[int] = frozenset(),
) -> None:
    """Note that *username* asked for the title ("movie" or "tv"); a second ask while the first
    is open adds what it asked for and started. *started* says this ask is what made something
    wanted: of a show the *seasons*, else the whole title. *asked_for* is the seasons of a show
    they asked to have, wanted already or not: None for the whole of it, none for an ask of no
    season, such as for another copy, whose own season is *copy_of*. A note that cannot be written is logged and let go: the
    ask it follows has been made."""
    claim = seasons if started else frozenset()
    asked_for = _WHOLE if asked_for is None else asked_for
    try:
        _record(conn, username, media_type, tmdb_id, now, claim, asked_for, copy_of)
    except sqlite3.Error:
        logger.warning("Failed to note a download request as %s's", username, exc_info=True)


def record_ask(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    via: str = "web",
    *,
    started: bool = False,
    seasons: frozenset[int] | None = None,
    asked_for: frozenset[int] | None = None,
    copy_of: frozenset[int] = frozenset(),
) -> None:
    """As record, for an ask *username* made themselves, which is their use of mediaman; not
    for one made for them, such as a swap mediaman carries on by itself. *via* says which door
    the ask came through; it is logged, as the request row has no place for it."""
    if via != "web":
        logger.info("download ask recorded user=%s type=%s via=%s", username, media_type, via)
    record(
        conn,
        username,
        media_type,
        tmdb_id,
        now,
        started=started,
        seasons=seasons,
        asked_for=asked_for,
        copy_of=copy_of,
    )
    mark_active(conn, username, now)


# What an ask switched on, and so what taking it back may switch off: these seasons of a show,
# none of them when empty, the whole title when None, and with TO_COME the whole show but for
# those spared, so that a season announced later is part of it.
_Claim = frozenset[int] | None


def _claim(started: int, seasons: str | None) -> _Claim:
    if not started:
        return frozenset()
    return None if seasons is None else frozenset(json.loads(seasons))


def _spared(season: int) -> int:
    """The mark of a season that is no part of a claim on the whole show."""
    return -(season + 2)


def whole_but(spared: Iterable[int]) -> frozenset[int]:
    """The claim on a whole show, the seasons it gets later too, but for those *spared*."""
    return _WHOLE | {_spared(n) for n in spared}


def _claims(claim: frozenset[int], season: int) -> bool:
    return _spared(season) not in claim if TO_COME in claim else season in claim


def _join(one: _Claim, other: _Claim) -> _Claim:
    if one is None or other is None:
        return None
    both = one | other
    if TO_COME not in both:
        return both
    spared = (m for m in both if m < TO_COME)
    return _WHOLE | {m for m in spared if not (_claims(one, -m - 2) or _claims(other, -m - 2))}


def _seasons_of(claim: _Claim, every: frozenset[int]) -> frozenset[int]:
    """The seasons of *claim*, a show's, where it has *every* one now."""
    if claim is not None and TO_COME not in claim:
        return claim
    return _WHOLE | {n for n in every if claim is None or _claims(claim, n)}


def _asked_for(stored: str | None) -> frozenset[int]:
    # A row that does not say is taken for the whole show: when in doubt nothing is stopped.
    return _WHOLE if stored is None else frozenset(json.loads(stored))


def seasons_of(conn: sqlite3.Connection, username: str, tmdb_id: int) -> frozenset[int] | None:
    """The seasons of the show that *username*'s open requests name; empty where none does, None
    where one is for the whole show."""
    rows = conn.execute(
        "SELECT r.asked_seasons FROM user_download_requests r JOIN admin_users u ON u.id = r.user_id"
        " WHERE u.username = ? AND r.media_type = 'tv' AND r.tmdb_id = ? AND r.done_at IS NULL",
        (username, tmdb_id),
    )
    named = frozenset().union(*(_asked_for(row[0]) for row in rows))
    return None if TO_COME in named else named


def seasons_asked_for(
    conn: sqlite3.Connection, tmdb_id: int, announced: frozenset[int], besides: str | None
) -> frozenset[int]:
    """The seasons of the show that an open request names, whoever's; one for the whole show asks
    for those *announced* too, but the one of *besides*, who is done with the show."""
    named: set[int] = set()
    for row in conn.execute(
        "SELECT u.username, r.asked_seasons FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id"
        " WHERE r.media_type = 'tv' AND r.tmdb_id = ? AND r.done_at IS NULL",
        (tmdb_id,),
    ):
        asked = _asked_for(row[1])
        named |= {n for n in asked if n >= 0}
        if TO_COME in asked and row[0] != besides:
            named |= announced
    return frozenset(named)


def _set_claim(conn: sqlite3.Connection, row_id: int, claim: _Claim) -> None:
    conn.execute(
        "UPDATE user_download_requests SET started = ?, started_seasons = ? WHERE id = ?",
        (claim != frozenset(), json.dumps(sorted(claim)) if claim else None, row_id),
    )


def _record(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    now: datetime,
    claim: _Claim,
    asked_for: frozenset[int],
    copy_of: frozenset[int],
) -> None:
    with conn:
        new = conn.execute(
            "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
            " SELECT u.id, ?2, ?3, ?4 FROM admin_users u WHERE u.username = ?1"
            " AND NOT EXISTS (SELECT 1 FROM user_download_requests r WHERE r.user_id = u.id"
            " AND r.media_type = ?2 AND r.tmdb_id = ?3 AND r.done_at IS NULL)",
            (username, media_type, tmdb_id, now.isoformat()),
        ).rowcount
        row = conn.execute(
            "SELECT r.id, r.started, r.started_seasons, r.asked_seasons"
            " FROM user_download_requests r"
            " JOIN admin_users u ON u.id = r.user_id WHERE u.username = ? AND r.media_type = ?"
            " AND r.tmdb_id = ? AND r.done_at IS NULL",
            (username, media_type, tmdb_id),
        ).fetchone()
        if row is not None:
            _set_claim(conn, row[0], _join(_claim(row[1], row[2]), claim))
            every = asked_for if new else asked_for | _asked_for(row[3])
            conn.execute(
                "UPDATE user_download_requests SET asked_seasons = ? WHERE id = ?",
                (json.dumps(sorted(every)), row[0]),
            )
            conn.execute(
                "INSERT INTO asks (user_id, media_type, tmdb_id, seasons, asked_at)"
                " SELECT id, ?, ?, ?, ? FROM admin_users WHERE username = ?",
                (
                    media_type,
                    tmdb_id,
                    json.dumps(sorted(asked_for | copy_of)),
                    now.isoformat(),
                    username,
                ),
            )


def disclaim(
    conn: sqlite3.Connection,
    media_type: str,
    tmdb_id: int,
    seasons: frozenset[int] | None = None,
) -> None:
    """An admin wants the title, or these *seasons* of it, for themselves: no open request
    stops that when it is taken back, and the asks a stop ended are open again."""
    # Imported here: what those modules read imports this one.
    from mediaman.domain.downloads.cancelled import restored
    from mediaman.domain.downloads.notifications import reopen_stopped

    with write_transaction(conn):
        reopen_stopped(conn, media_type, tmdb_id, seasons)
        restored(conn, media_type, tmdb_id, seasons)
        rows = conn.execute(
            "SELECT id, started, started_seasons FROM user_download_requests"
            " WHERE media_type = ? AND tmdb_id = ? AND done_at IS NULL AND started = 1",
            (media_type, tmdb_id),
        ).fetchall()
        for row_id, started, held in rows:
            claim = _claim(started, held)
            left: frozenset[int]
            if seasons is None:
                left = frozenset()
            elif claim is None or TO_COME in claim:
                left = (claim or _WHOLE) | {_spared(n) for n in seasons}
            else:
                left = claim - seasons
            _set_claim(conn, row_id, left)


def took_back(
    conn: sqlite3.Connection, username: str, media_type: str, tmdb_id: int
) -> datetime | None:
    """When *username* last took back their request of the title; None when they never did."""
    row = conn.execute(
        "SELECT c.cancelled_at FROM cancelled_requests c JOIN admin_users u ON u.id = c.user_id"
        " WHERE u.username = ? AND c.media_type = ? AND c.tmdb_id = ?",
        (username, media_type, tmdb_id),
    ).fetchone()
    return None if row is None else parse_iso_utc(row[0])


def forget(
    conn: sqlite3.Connection,
    username: str,
    media_type: str,
    tmdb_id: int,
    tvdb_id: int | None,
    now: datetime,
    every: frozenset[int] = frozenset(),
) -> frozenset[int] | None:
    """Take back *username*'s request of the title: it is no longer theirs, and no mail of it
    follows. Returns what should stop being fetched with it, of what their requests switched on:
    of a film None for all of it, of a show the seasons nobody else waits for, TO_COME for those
    yet to come; empty when nothing. *every* is each season of the show but Specials. What
    somebody does wait for passes to them."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository import asked

    title = (media_type, tmdb_id)
    with write_transaction(conn):
        user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
        if user is None:
            return frozenset()
        theirs = (
            " FROM user_download_requests WHERE user_id = ? AND media_type = ? AND tmdb_id = ?"
            " AND done_at IS NULL"
        )
        claim: _Claim = frozenset()
        for row in conn.execute(f"SELECT started, started_seasons{theirs}", (user[0], *title)):
            claim = _join(claim, _claim(*row))
        conn.execute(f"DELETE{theirs}", (user[0], *title))
        conn.execute(
            "UPDATE asks SET ended_at = ? WHERE user_id = ? AND media_type = ?"
            " AND tmdb_id = ? AND ended_at IS NULL",
            (now.isoformat(), user[0], *title),
        )
        asked.close_notices(conn, username, media_type, tmdb_id, tvdb_id, now)
        asked.forget_card(username, f"{media_type}-{tmdb_id}")
        conn.execute(
            "INSERT INTO cancelled_requests (user_id, media_type, tmdb_id, cancelled_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT (user_id, media_type, tmdb_id)"
            " DO UPDATE SET cancelled_at = excluded.cancelled_at",
            (user[0], *title, now.isoformat()),
        )
        others = conn.execute(
            "SELECT id, started, started_seasons, asked_seasons FROM user_download_requests"
            " WHERE media_type = ? AND tmdb_id = ? AND done_at IS NULL"
            " ORDER BY requested_at, id",
            title,
        ).fetchall()
        owed = asked.owed_seasons(conn, media_type, tmdb_id, tvdb_id)
        # What passes to somebody still waiting.
        left = claim
        if media_type == "movie":
            stop = frozenset() if others or owed else claim
        else:
            waited = frozenset().union(
                *(_asked_for(row["asked_seasons"]) for row in others),
                (TO_COME if season is None else season for season in owed),
            )
            claimed = _seasons_of(claim, every)
            stop = frozenset() if TO_COME in waited else claimed - waited
            if stop:
                left = claimed - stop
        if others:
            heir = others[0]
            _set_claim(conn, heir["id"], _join(_claim(heir[1], heir[2]), left))
        return stop


def withdraw(conn: sqlite3.Connection, media_type: str, tmdb_id: int, at: datetime) -> None:
    """Take back what ``record`` noted at *at*. Does not commit."""
    conn.execute(
        "DELETE FROM user_download_requests"
        " WHERE media_type = ? AND tmdb_id = ? AND requested_at = ?",
        (media_type, tmdb_id, at.isoformat()),
    )
    conn.execute(
        "DELETE FROM asks WHERE media_type = ? AND tmdb_id = ? AND asked_at = ?",
        (media_type, tmdb_id, at.isoformat()),
    )


def owner_of(conn: sqlite3.Connection, email: str | None) -> str | None:
    """The one person whose email is *email*; None when nobody's, more than one person's, or it
    cannot be read."""
    if not email:
        return None
    try:
        rows = conn.execute(
            "SELECT username FROM admin_users WHERE email = ? COLLATE NOCASE", (email.strip(),)
        ).fetchall()
    except sqlite3.Error:
        logger.warning("Failed to read whose email a download link was sent to", exc_info=True)
        return None
    return rows[0][0] if len(rows) == 1 else None


def settle(
    conn: sqlite3.Connection,
    items: Iterable[StripItem],
    now: datetime,
    upcoming: Iterable[Mapping[str, object]] = (),
) -> None:
    """Mark done each open request whose title *items*, everything the services list, no longer
    has on its way, nor *upcoming*, what waits until it comes out; and
    forget those done longer ago than DONE_KEPT."""
    coming = {(_type_of(i), i.tmdb_id) for i in items if i.state != "ready" and i.tmdb_id}
    for title in upcoming:
        tmdb_id = title.get("tmdb_id")
        if isinstance(tmdb_id, int) and tmdb_id:
            coming.add(("movie" if title.get("media_type") == "movie" else "tv", tmdb_id))
    with conn:
        rows = conn.execute(
            "SELECT id, media_type, tmdb_id FROM user_download_requests"
            " WHERE done_at IS NULL AND requested_at <= ?",
            ((now - LISTED_WITHIN).isoformat(),),
        ).fetchall()
        done = [(now.isoformat(), r[0]) for r in rows if (r[1], r[2]) not in coming]
        conn.executemany("UPDATE user_download_requests SET done_at = ? WHERE id = ?", done)
        conn.execute(
            "DELETE FROM user_download_requests WHERE done_at < ?",
            ((now - DONE_KEPT).isoformat(),),
        )


def askers(conn: sqlite3.Connection) -> dict[tuple[str, int], list[str]]:
    """Who has a request open of each title, by its kind ("movie" or "tv") and TMDB id, in the
    order they asked."""
    found: dict[tuple[str, int], list[str]] = {}
    for media_type, tmdb_id, username in conn.execute(
        "SELECT r.media_type, r.tmdb_id, u.username FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE r.done_at IS NULL"
        " ORDER BY r.requested_at, r.id"
    ):
        names = found.setdefault((media_type, tmdb_id), [])
        if username not in names:
            names.append(username)
    return found


def coming_mine(conn: sqlite3.Connection, username: str, coming: Iterable[tuple[str, int]]) -> int:
    """How many of the titles *coming*, by kind and TMDB id, *username* has a request open of."""
    names = askers(conn)
    return sum(username in names.get(key, ()) for key in coming)


def mine(
    conn: sqlite3.Connection, username: str, items: Iterable[StripItem]
) -> dict[str, datetime]:
    """The keys of *items* that *username* asked for, each with when they asked: one on its way
    while their request is open; one that is done, when it finished after they asked and before
    the request was done."""
    asked: dict[tuple[str, int], list[tuple[datetime, datetime | None]]] = {}
    for media_type, tmdb_id, at, done in conn.execute(
        "SELECT r.media_type, r.tmdb_id, r.requested_at, r.done_at FROM user_download_requests r"
        " JOIN admin_users u ON u.id = r.user_id WHERE u.username = ?",
        (username,),
    ):
        requested = parse_iso_utc(at)
        if requested is not None:
            asked.setdefault((media_type, tmdb_id), []).append((requested, parse_iso_utc(done)))

    def asked_at(item: StripItem) -> datetime | None:
        spans = asked.get((_type_of(item), item.tmdb_id or 0), [])
        if item.state != "ready":
            return max((at for at, done in spans if done is None), default=None)
        if item.finished_at is None:
            return None
        finished = item.finished_at
        return max(
            (
                at
                for at, done in spans
                if at.timestamp() <= finished and (done is None or finished <= done.timestamp())
            ),
            default=None,
        )

    found = {item.key: asked_at(item) for item in items if item.tmdb_id}
    return {key: at for key, at in found.items() if at is not None}
