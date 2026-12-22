"""Repository functions for each person's Watch progress.

Progress lives only in mediaman's ``watch_progress`` table; nothing here
talks to Plex. Every read is scoped to one username.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from mediaman.domain.ai.picks.plays import record_play
from mediaman.domain.library.activity.last_active import mark_active
from mediaman.platform.db import write_transaction
from mediaman.shared.format import ensure_tz
from mediaman.shared.time import parse_iso_utc

# Fraction of the duration past which an item counts as watched, or its credits' start if earlier.
WATCHED_FRACTION = 0.9
# Seconds actually played before a play counts as a watch for cleanup;
# shorter items need to be played to the watched mark instead.
CREDIT_SECONDS = 300.0
# A movie needs more than this many seconds in to show in Continue watching.
MIN_RESUME_SECONDS = 30.0
# Most recent shows and movies read for Continue watching, well above the cards a row can hold.
_CONTINUE_CANDIDATES = 200

# A row made by a mark was never played: this time sorts it behind every play, so marking an
# old episode cannot become the place to resume from.
NEVER_PLAYED = "1970-01-01T00:00:00+00:00"

# Keys per IN (...) so a large library stays under SQLite's bound-parameter limit.
_IN_CHUNK = 500

_COLUMNS = (
    "rating_key, media_item_id, show_rating_key, position_s, duration_s, watched, updated_at,"
    " seen_at"
)


@dataclass(frozen=True, slots=True)
class WatchProgress:
    rating_key: str
    media_item_id: str | None
    show_rating_key: str | None
    position_s: float
    duration_s: float
    watched: bool
    updated_at: str
    seen_at: str | None = None

    @property
    def seen(self) -> bool:
        """Finished now or once before, or marked watched by hand."""
        return self.watched or self.seen_at is not None

    @property
    def played(self) -> bool:
        """False when the row only holds a mark."""
        return self.updated_at > NEVER_PLAYED


@dataclass(frozen=True, slots=True)
class KeptProgress(WatchProgress):
    """Progress set aside while the title was away, read before the scan gives it back."""


@dataclass(frozen=True, slots=True)
class MarkTarget:
    """One movie or episode to mark watched, as its progress row would be keyed."""

    rating_key: str
    media_item_id: str
    show_rating_key: str | None
    duration_s: float


@dataclass(frozen=True, slots=True)
class MarkChange:
    """What one row was before a mark or unmark, and the seen time it left there."""

    rating_key: str
    watched: bool
    seen_at: str | None
    position_s: float
    updated_at: str
    new_seen_at: str | None
    new: bool = False  # the mark made the row


@dataclass(frozen=True, slots=True)
class ContinueCard:
    """One Continue watching card: a movie, or the last-played episode of a show.

    When *find_next* is true the show's last-played episode
    (``progress.rating_key``) is finished, and the caller must look up the
    next unwatched episode after it; if there is none the show drops out.
    """

    progress: WatchProgress
    find_next: bool


def _finite(value: float) -> float:
    """Return *value* as a non-negative finite float (NaN, infinities and negatives become 0)."""
    value = float(value)
    if not math.isfinite(value) or value < 0:
        return 0.0
    return value


def _row_to_progress(row: sqlite3.Row) -> WatchProgress:
    return WatchProgress(
        rating_key=row["rating_key"],
        media_item_id=row["media_item_id"],
        show_rating_key=row["show_rating_key"],
        position_s=row["position_s"],
        duration_s=row["duration_s"],
        watched=bool(row["watched"]),
        updated_at=row["updated_at"],
        seen_at=row["seen_at"],
    )


def _utc_iso(now: datetime) -> str:
    return ensure_tz(now).astimezone(UTC).isoformat()


def is_watched(position_s: float, duration_s: float, credits_s: float | None = None) -> bool:
    """Whether a place this far into an item is past where it counts as watched: its final
    credits, where they are known and come first, or the watched mark."""
    duration = _finite(duration_s)
    watched_from = WATCHED_FRACTION * duration
    if credits_s is not None:
        watched_from = min(watched_from, credits_s)
    return duration > 0 and min(_finite(position_s), duration) >= watched_from


def save_progress(
    conn: sqlite3.Connection,
    *,
    username: str,
    rating_key: str,
    media_item_id: str | None,
    show_rating_key: str | None,
    position_s: float,
    duration_s: float,
    played_s: float,
    now: datetime,
    credits_s: float | None = None,
) -> bool:
    """Store *username*'s position in *rating_key* and return whether it is watched.

    *played_s* is the time actually played on the page so far. Once it
    reaches five minutes (or the watched mark of a shorter item) the row's
    ``credited_at`` is set to *now*, which the cleanup scan reads as a
    watch. *credits_s* is where the final credits start, if known: an item is
    watched from there, or from the watched mark where that comes first; it
    has no part in ``credited_at``. The watched flag follows the position on every save, so playing
    a watched item again from the start makes it in progress again; that it
    was once watched, or marked so, stays in ``seen_at``.
    """
    duration = _finite(duration_s)
    position = _finite(position_s)
    if duration > 0:
        position = min(position, duration)
    watched = is_watched(position, duration, credits_s)
    threshold = min(CREDIT_SECONDS, WATCHED_FRACTION * duration) if duration > 0 else CREDIT_SECONDS
    now_iso = _utc_iso(now)
    credited_at = now_iso if _finite(played_s) >= threshold else None
    # with conn: a failed write rolls back, so the connection is not left holding the lock
    with conn:
        conn.execute(
            "INSERT INTO watch_progress (username, rating_key, media_item_id, show_rating_key,"
            " position_s, duration_s, watched, credited_at, updated_at, seen_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(username, rating_key) DO UPDATE SET"
            " media_item_id = excluded.media_item_id,"
            " show_rating_key = excluded.show_rating_key,"
            " position_s = excluded.position_s,"
            " duration_s = excluded.duration_s,"
            " watched = excluded.watched,"
            " credited_at = COALESCE(excluded.credited_at, watch_progress.credited_at),"
            " updated_at = excluded.updated_at,"
            # A row watched before seen_at existed carries its watch over when played again.
            " seen_at = COALESCE(watch_progress.seen_at, excluded.seen_at,"
            " CASE WHEN watch_progress.watched = 1 THEN watch_progress.updated_at END)",
            (
                username,
                rating_key,
                media_item_id,
                show_rating_key,
                position,
                duration,
                int(watched),
                credited_at,
                now_iso,
                now_iso if watched else None,
            ),
        )
        if credited_at:
            record_play(conn, username, media_item_id, show_rating_key, credited_at)
    mark_active(conn, username, now)
    return watched


def mark_watched(
    conn: sqlite3.Connection, username: str, targets: Sequence[MarkTarget], now: datetime
) -> list[MarkChange]:
    """Mark *targets* watched for *username*; returns what each row it changed was before.

    Never sets ``credited_at``, nor the media item of an existing row: the
    cleanup scan reads those, and a mark is not a watch.
    """
    now_iso = _utc_iso(now)
    changes: list[MarkChange] = []
    with write_transaction(conn):
        held = get_progress(conn, username, [t.rating_key for t in targets])
        for target in targets:
            row = held.get(target.rating_key)
            if row is None:
                conn.execute(
                    "INSERT INTO watch_progress (username, rating_key, media_item_id,"
                    " show_rating_key, position_s, duration_s, watched, updated_at, seen_at, marked_at)"
                    " VALUES (?, ?, ?, ?, 0, ?, 1, ?, ?, ?)",
                    (
                        username,
                        target.rating_key,
                        target.media_item_id,
                        target.show_rating_key,
                        _finite(target.duration_s),
                        NEVER_PLAYED,
                        now_iso,
                        now_iso,
                    ),
                )
                changes.append(
                    MarkChange(target.rating_key, False, None, 0.0, NEVER_PLAYED, now_iso, True)
                )
            elif not row.watched:
                seen_at = row.seen_at or now_iso
                conn.execute(
                    "UPDATE watch_progress SET watched = 1, seen_at = ?,"
                    " marked_at = COALESCE(marked_at, ?)"
                    " WHERE username = ? AND rating_key = ?",
                    (seen_at, now_iso, username, target.rating_key),
                )
                changes.append(_change(row, seen_at))
    return changes


def _change(row: WatchProgress, new_seen_at: str | None) -> MarkChange:
    return MarkChange(
        row.rating_key, row.watched, row.seen_at, row.position_s, row.updated_at, new_seen_at
    )


def progress_of(
    conn: sqlite3.Connection, username: str, kind: str, key: str
) -> list[WatchProgress]:
    """*username*'s progress rows of a movie, episode, season or show (without its specials)."""
    where = {
        "movie": "rating_key = ?",
        "episode": "rating_key = ?",
        # a row saved without its season, or under another one's, is found by its episode
        "season": "(media_item_id = ? OR rating_key IN (SELECT json_extract(e.value, '$.key')"
        " FROM media_items mi, json_each(mi.episode_keys) e WHERE mi.id = ?))",
        "show": "show_rating_key = ? AND COALESCE(media_item_id, '') NOT IN"
        " (SELECT id FROM media_items WHERE season_number = 0)",
    }[kind]
    # rationale: *where* is one of the fixed fragments above; every value is bound
    rows = conn.execute(  # nosec B608
        f"SELECT {_COLUMNS} FROM watch_progress WHERE username = ? AND {where}",
        (username, *[key] * where.count("?")),
    ).fetchall()
    return [_row_to_progress(row) for row in rows]


def unmark_watched(
    conn: sqlite3.Connection, username: str, kind: str, key: str
) -> list[MarkChange]:
    """Mark a movie, episode, season or show not watched for *username*; returns what each
    row it changed was before.

    The rows stay (they carry the cleanup scan's credit); one past the
    watched mark starts over, any other keeps its place. A show's specials
    are left alone, as marking the show leaves them.
    """
    with write_transaction(conn):
        changes = [_change(r, None) for r in progress_of(conn, username, kind, key) if r.seen]
        conn.executemany(
            # A row watched past its credits starts over too: it holds no credits column, but a
            # played row under the watched mark with watched=1 was watched there (a mark dates
            # marked_at at or after its last play).
            "UPDATE watch_progress SET watched = 0, seen_at = NULL, marked_at = NULL, position_s ="
            " CASE WHEN duration_s > 0 AND (position_s >= ? * duration_s"
            " OR (watched = 1 AND (marked_at IS NULL OR marked_at < updated_at)))"
            " THEN 0 ELSE position_s END"
            " WHERE username = ? AND rating_key = ?",
            [(WATCHED_FRACTION, username, c.rating_key) for c in changes],
        )
    return changes


def restore_marks(conn: sqlite3.Connection, username: str, changes: Sequence[MarkChange]) -> int:
    """Put *username*'s rows back as they were before a mark or unmark; returns how many were.

    A row marked again since is left alone, and one played since keeps the
    place and state of that play. A row the mark made goes.
    """
    if not changes:
        return 0
    with write_transaction(conn):
        restored = conn.executemany(
            "UPDATE watch_progress SET seen_at = ?,"
            # Undoing a mark clears its date; undoing an unmark gives back that of a row only a
            # mark made.
            " marked_at = CASE WHEN ? IS NULL THEN COALESCE(marked_at, ?) END,"
            " watched = CASE WHEN updated_at = ? THEN ? ELSE watched END,"
            " position_s = CASE WHEN updated_at = ? THEN ? ELSE position_s END"
            " WHERE username = ? AND rating_key = ? AND seen_at IS ?",
            [
                (
                    c.seen_at,
                    c.new_seen_at,
                    c.seen_at if c.updated_at == NEVER_PLAYED else None,
                    c.updated_at,
                    int(c.watched),
                    c.updated_at,
                    c.position_s,
                    username,
                    c.rating_key,
                    c.new_seen_at,
                )
                for c in changes
            ],
        ).rowcount
        conn.executemany(
            "DELETE FROM watch_progress WHERE username = ? AND rating_key = ? AND watched = 0"
            " AND seen_at IS NULL AND credited_at IS NULL AND updated_at = ?",
            [(username, c.rating_key, NEVER_PLAYED) for c in changes if c.new],
        )
    return restored


def dismiss(conn: sqlite3.Connection, username: str, title_key: str, now: datetime) -> None:
    """Hide a movie or show (by rating key) from *username*'s Continue watching until played."""
    with conn:
        conn.execute(
            "INSERT INTO watch_dismissed (username, title_key, dismissed_at) VALUES (?, ?, ?)"
            " ON CONFLICT(username, title_key) DO UPDATE SET dismissed_at = excluded.dismissed_at",
            (username, title_key, _utc_iso(now)),
        )
        # A title gone from the library, with no progress left or set aside, has nothing to hide.
        conn.execute(
            "DELETE FROM watch_dismissed WHERE title_key NOT IN ("
            "SELECT id FROM media_items"
            " UNION SELECT show_rating_key FROM media_items WHERE show_rating_key IS NOT NULL"
            " UNION SELECT COALESCE(show_rating_key, rating_key) FROM watch_progress"
            " UNION SELECT COALESCE(show_rating_key, rating_key) FROM pruned_progress)"
        )


def undismiss(conn: sqlite3.Connection, username: str, title_key: str) -> None:
    with conn:
        conn.execute(
            "DELETE FROM watch_dismissed WHERE username = ? AND title_key = ?",
            (username, title_key),
        )


def seen_movies(conn: sqlite3.Connection, username: str) -> set[str]:
    """The rating keys of the movies *username* has seen."""
    rows = conn.execute(
        "SELECT rating_key FROM watch_progress WHERE username = ? AND show_rating_key IS NULL"
        " AND (watched = 1 OR seen_at IS NOT NULL)",
        (username,),
    )
    return {row["rating_key"] for row in rows}


def kept_place(conn: sqlite3.Connection, username: str, media_item_id: str) -> float | None:
    """Where *username* left the film *media_item_id*, in seconds, in the library or set aside
    while it is away; None where they had not begun it, or had watched it."""
    row = conn.execute(
        "SELECT position_s FROM (SELECT position_s, watched, updated_at FROM watch_progress"
        " WHERE username = ? AND media_item_id = ? UNION ALL SELECT position_s, watched, updated_at"
        " FROM pruned_progress WHERE username = ? AND media_item_id = ?)"
        " WHERE watched = 0 AND position_s > 0 ORDER BY updated_at DESC LIMIT 1",
        (username, media_item_id, username, media_item_id),
    ).fetchone()
    return None if row is None else float(row["position_s"])


def kept_place_by_tmdb_id(conn: sqlite3.Connection, username: str, tmdb_id: int) -> float | None:
    """Where *username* left the film with TMDB id *tmdb_id* while it was away, in seconds, for
    a film back in the library whose progress the scan has not given back yet; None where they
    had not begun it, or had watched it."""
    row = conn.execute(
        "SELECT position_s FROM pruned_progress WHERE username = ? AND tmdb_id = ?"
        " AND episode_path IS NULL AND season_number IS NULL"
        " AND watched = 0 AND position_s > ? ORDER BY updated_at DESC LIMIT 1",
        (username, tmdb_id, MIN_RESUME_SECONDS),
    ).fetchone()
    return None if row is None else float(row["position_s"])


SetAsideWatch = tuple[str, str, "float | None"]


def set_aside_last_watches(
    conn: sqlite3.Connection, tmdb_id: int | None = None
) -> dict[int, SetAsideWatch]:
    """When anybody last watched each film while it was away, by TMDB id (of *tmdb_id* alone,
    if given): the time, who, and how far they were (None where they had finished it). It is
    of a film back in the library whose progress the scan has not given back yet; a film
    nobody had begun is not in it."""
    rows = conn.execute(
        "SELECT tmdb_id, updated_at, username, position_s, watched FROM pruned_progress"
        " WHERE tmdb_id IS NOT NULL AND (? IS NULL OR tmdb_id = ?)"
        " AND episode_path IS NULL AND season_number IS NULL"
        " AND (position_s > 0 OR watched = 1) ORDER BY updated_at DESC",
        (tmdb_id, tmdb_id),
    )
    out: dict[int, SetAsideWatch] = {}
    for row in rows:
        if row["tmdb_id"] not in out:
            far = (
                row["position_s"]
                if not row["watched"] and row["position_s"] > MIN_RESUME_SECONDS
                else None
            )
            out[row["tmdb_id"]] = (row["updated_at"], row["username"], far)
    return out


def set_aside_last_watch(conn: sqlite3.Connection, tmdb_id: int) -> SetAsideWatch | None:
    """The last watch set aside for the film with TMDB id *tmdb_id*, or None."""
    return set_aside_last_watches(conn, tmdb_id).get(tmdb_id)


def set_aside_film_watches(conn: sqlite3.Connection) -> dict[str, str]:
    """When each library film was last watched while it was away, by library id, in one read for
    every film: the same watch as set_aside_last_watch says."""
    aside = set_aside_last_watches(conn)
    films = conn.execute(
        "SELECT id, tmdb_id FROM media_items WHERE media_type = 'movie' AND tmdb_id IS NOT NULL"
    )
    return {row["id"]: aside[row["tmdb_id"]][0] for row in films if row["tmdb_id"] in aside}


def later(a: str | None, b: str | None) -> str | None:
    """The later of two ISO times, either of which may be missing."""
    if not a or not b:
        return a or b
    pa, pb = parse_iso_utc(a), parse_iso_utc(b)
    return a if pa is None or pb is None or pa >= pb else b


def kept_show_places(
    conn: sqlite3.Connection, username: str, tvdb_id: int | None, tmdb_id: int | None
) -> dict[tuple[int, int], KeptProgress]:
    """*username*'s progress set aside from a show's evicted episodes, by (season, episode
    number), for episodes back in the library whose progress the scan has not given back yet."""
    return kept_places_of(conn, username, [(tvdb_id, tmdb_id)])[0]


def kept_places_of(
    conn: sqlite3.Connection, username: str, shows: Sequence[tuple[int | None, int | None]]
) -> list[dict[tuple[int, int], KeptProgress]]:
    """``kept_show_places`` of each of *shows*, a TVDB and a TMDB id, read all at once."""
    found: list[dict[tuple[int, int], KeptProgress]] = [{} for _ in shows]
    by_tvdb: dict[int, list[int]] = {}
    by_tmdb: dict[int, list[int]] = {}
    for place, (tvdb_id, tmdb_id) in enumerate(shows):
        if tvdb_id:
            by_tvdb.setdefault(tvdb_id, []).append(place)
        if tmdb_id:
            by_tmdb.setdefault(tmdb_id, []).append(place)
    if not by_tvdb and not by_tmdb:
        return found
    rows = conn.execute(
        "SELECT rating_key, position_s, duration_s, watched, updated_at, seen_at, season_number,"
        " episode_number, tvdb_id, tmdb_id FROM pruned_progress WHERE username = ?"
        " AND season_number IS NOT NULL AND episode_number IS NOT NULL"
        " AND (tvdb_id IN (SELECT value FROM json_each(?))"
        " OR tmdb_id IN (SELECT value FROM json_each(?))) ORDER BY updated_at",
        (username, json.dumps(list(by_tvdb)), json.dumps(list(by_tmdb))),
    )
    for row in rows:
        kept = KeptProgress(
            row["rating_key"],
            None,
            None,
            row["position_s"],
            row["duration_s"],
            bool(row["watched"]),
            row["updated_at"],
            row["seen_at"],
        )
        for place in {*by_tvdb.get(row["tvdb_id"], ()), *by_tmdb.get(row["tmdb_id"], ())}:
            found[place][row["season_number"], row["episode_number"]] = kept
    return found


def get_progress(
    conn: sqlite3.Connection, username: str, rating_keys: Sequence[str]
) -> dict[str, WatchProgress]:
    """Return *username*'s progress for each of *rating_keys* that has any, by rating key."""
    found: dict[str, WatchProgress] = {}
    for start in range(0, len(rating_keys), _IN_CHUNK):
        chunk = rating_keys[start : start + _IN_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        # rationale: IN-clause batching — only "?" placeholders interpolated; every value is bound
        rows = conn.execute(  # nosec B608
            f"SELECT {_COLUMNS} FROM watch_progress"
            f" WHERE username = ? AND rating_key IN ({placeholders})",
            (username, *chunk),
        ).fetchall()
        found.update({row["rating_key"]: _row_to_progress(row) for row in rows})
    return found


def show_progress(
    conn: sqlite3.Connection, username: str, show_rating_key: str
) -> dict[str, WatchProgress]:
    """Return *username*'s progress on every episode of one show, by episode rating key."""
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM watch_progress WHERE username = ? AND show_rating_key = ?",  # nosec B608
        (username, show_rating_key),
    ).fetchall()
    return {row["rating_key"]: _row_to_progress(row) for row in rows}


def progress_of_shows(
    conn: sqlite3.Connection, username: str, show_rating_keys: Collection[str]
) -> dict[str, dict[str, WatchProgress]]:
    """``show_progress`` of each of the shows, read at once."""
    found: dict[str, dict[str, WatchProgress]] = {key: {} for key in show_rating_keys}
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM watch_progress WHERE username = ?"  # nosec B608
        " AND show_rating_key IN (SELECT value FROM json_each(?))",
        (username, json.dumps(list(found))),
    )
    for row in rows:
        found[row["show_rating_key"]][row["rating_key"]] = _row_to_progress(row)
    return found


def continue_watching(conn: sqlite3.Connection, username: str) -> list[ContinueCard]:
    """Return *username*'s Continue watching cards, most recently played first.

    One card per movie or show. A movie appears while it is unwatched and
    more than MIN_RESUME_SECONDS in. A show is represented by its most
    recently played episode: unwatched, it is the episode to resume;
    watched, the card has ``find_next`` set (see ContinueCard). A title
    dismissed since it was last played is left out, and so is a show of
    which nothing was played, or nothing is seen or begun any more.
    """
    # The latest row per show (or per movie) is picked in SQL, so one long binge of a show
    # cannot push every other show and movie out of the rows read.
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM ("  # nosec B608
        f"SELECT {_COLUMNS}, COALESCE(show_rating_key, rating_key) AS title_key,"
        " MAX(watched = 1 OR seen_at IS NOT NULL OR position_s > 0) OVER ("
        "PARTITION BY COALESCE(show_rating_key, rating_key)) AS begun,"
        " ROW_NUMBER() OVER ("
        "PARTITION BY COALESCE(show_rating_key, rating_key)"
        " ORDER BY updated_at DESC, rating_key) AS rn"
        " FROM watch_progress WHERE username = ?) latest"
        " WHERE rn = 1 AND updated_at > ?"
        " AND (CASE WHEN show_rating_key IS NOT NULL THEN begun"
        " ELSE watched = 0 AND position_s > ? END)"
        " AND NOT EXISTS (SELECT 1 FROM watch_dismissed d WHERE d.username = ?"
        " AND d.title_key = latest.title_key AND d.dismissed_at >= latest.updated_at)"
        " ORDER BY updated_at DESC, rating_key LIMIT ?",
        (username, NEVER_PLAYED, MIN_RESUME_SECONDS, username, _CONTINUE_CANDIDATES),
    ).fetchall()
    cards: list[ContinueCard] = []
    for row in rows:
        progress = _row_to_progress(row)
        cards.append(
            ContinueCard(
                progress=progress,
                find_next=progress.show_rating_key is not None and progress.watched,
            )
        )
    return cards
