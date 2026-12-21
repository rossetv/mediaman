"""Carry mediaman's own rows keyed by Sonarr and Radarr ids over to the engine's ids.

``language_copies`` and ``title_swaps`` name a title by ``service`` and ``arr_id`` (and an
episode, its episodes and the file it replaces by their arr ids); ``pending_unmonitors``
holds deletions the arr was never told of, so it still has them monitored and the migration
copied them as wanted. Once the engine takes over, ``rekey`` rewrites the first two through
``arr_id_map`` and marks the titles of the third evicted, so the engine does not download
again what was deleted. ``service`` keeps its value and now says the kind: ``radarr`` a
movie, ``sonarr`` a series. ``pending_unmonitors`` itself is left as it is, for the arrs
should the switch be rolled back.

It runs once, when the engine is switched on, after the migration has filled
``arr_id_map``: the arr code still in charge before that reads these rows by arr ids. It
refuses while a swap or a language copy is under way, since those are followed through the
arr. A run after one that finished changes nothing. A row whose id the map lacks is kept,
its id negated so that it never names an engine row, and listed in what comes back.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field

from mediaman.domain.engine.library import wanted
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.state import own_transaction

logger = logging.getLogger(__name__)

#: The ``engine_meta`` key set, with the time, by the run that rewrote the rows.
REKEYED_KEY = "arr_rekeyed_at"

# Swap steps that still move on through the arr: under way, or waiting to go again.
_SWAP_UNDER_WAY = ("looking", "downloading", "replacing", "waiting", "retry")
_TITLE_KIND = {"radarr": "movie", "sonarr": "series"}
_FILE_KIND = {"radarr": "moviefile", "sonarr": "episodefile"}


class RekeyRefused(RuntimeError):
    """A precondition does not hold; nothing was changed."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Rekeyed:
    """What a run did. *unmatched* names each id the map lacked, as ``table key column=id``."""

    already_done: bool = False
    rows: dict[str, int] = field(default_factory=dict)
    evicted: int = 0
    unmatched: list[str] = field(default_factory=list)


def problems(conn: sqlite3.Connection) -> list[str]:
    """Why the rows cannot be carried over now, in plain words; empty when they can."""
    found = []
    marks = ", ".join("?" for _ in _SWAP_UNDER_WAY)
    swaps = conn.execute(
        f"SELECT COUNT(*) FROM title_swaps WHERE step IN ({marks})", _SWAP_UNDER_WAY
    ).fetchone()[0]
    if swaps:
        found.append(f"{swaps} swaps for another copy are under way; let them finish first")
    marking = conn.execute(
        "SELECT COUNT(*) FROM title_swap_marks WHERE mark_pending = 1"
    ).fetchone()[0]
    if marking:
        found.append(f"{marking} swapped titles are still to be marked in Sonarr or Radarr")
    asked = conn.execute("SELECT COUNT(*) FROM language_copies WHERE state = 'asked'").fetchone()[0]
    if asked:
        found.append(f"{asked} copies in another language are still on their way")
    if conn.execute("SELECT 1 FROM arr_id_map LIMIT 1").fetchone() is None and _has_rows(conn):
        found.append("the move from Sonarr and Radarr has not run, so there is nothing to key by")
    return found


def rekey(conn: sqlite3.Connection, *, now: str) -> Rekeyed:
    """Carry the rows over, once; see the module note. Raises RekeyRefused, changing
    nothing, when ``problems`` finds any. Commits on its own: call with no transaction open."""
    found = problems(conn)
    if found:
        raise RekeyRefused(found)
    done = Rekeyed()
    _evict_unmonitored(conn, now, done)
    with own_transaction(conn):
        if conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (REKEYED_KEY,)).fetchone():
            done.already_done = True
            return done
        done.rows["language_copies"] = _language_copies(conn, done.unmatched)
        done.rows["title_swaps"] = _title_swaps(conn, done.unmatched)
        conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, ?)", (REKEYED_KEY, now))
    for line in done.unmatched:
        logger.warning("no engine row for %s; the row is kept and names nothing", line)
    return done


def _has_rows(conn: sqlite3.Connection) -> bool:
    return any(
        conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None
        for table in ("language_copies", "title_swaps", "pending_unmonitors")
    )


def _mapped(
    conn: sqlite3.Connection,
    service: str,
    arr_kind: str,
    arr_id: int | None,
    where: str,
    unmatched: list[str],
) -> int | None:
    if arr_id is None or arr_id < 0:
        return arr_id
    engine = id_map.engine_id(conn, service, arr_kind, arr_id)
    if engine is None:
        unmatched.append(f"{where}={arr_id}")
        return -arr_id
    return engine


def _language_copies(conn: sqlite3.Connection, unmatched: list[str]) -> int:
    # Every new value comes from the rows as read here, so an engine id that equals another
    # row's arr id is never mapped a second time.
    rows = conn.execute(
        "SELECT id, service, arr_id, episode_id FROM language_copies ORDER BY id"
    ).fetchall()
    for row in rows:
        service, where = row["service"], f"language_copies {row['id']}"
        arr_id = _mapped(
            conn, service, _TITLE_KIND[service], row["arr_id"], f"{where} arr_id", unmatched
        )
        episode = _mapped(conn, "sonarr", "episode", row["episode_id"], f"{where} episode_id",
                          unmatched)  # fmt: skip
        conn.execute(
            "UPDATE language_copies SET arr_id = ?, episode_id = ? WHERE id = ?",
            (arr_id, episode, row["id"]),
        )
    return len(rows)


def _title_swaps(conn: sqlite3.Connection, unmatched: list[str]) -> int:
    rows = conn.execute(
        "SELECT rating_key, service, arr_id, episode_id, episode_ids, old_file_id"
        " FROM title_swaps ORDER BY rating_key"
    ).fetchall()
    for row in rows:
        service, where = row["service"], f"title_swaps {row['rating_key']}"
        arr_id = _mapped(
            conn, service, _TITLE_KIND[service], row["arr_id"], f"{where} arr_id", unmatched
        )
        episode = _mapped(conn, "sonarr", "episode", row["episode_id"], f"{where} episode_id",
                          unmatched)  # fmt: skip
        episodes = [
            _mapped(conn, "sonarr", "episode", int(i), f"{where} episode_ids", unmatched)
            for i in str(row["episode_ids"] or "").split(",")
            if i.strip()
        ]
        old_file = _mapped(conn, service, _FILE_KIND[service], row["old_file_id"],
                           f"{where} old_file_id", unmatched)  # fmt: skip
        conn.execute(
            "UPDATE title_swaps SET arr_id = ?, episode_id = ?, episode_ids = ?, old_file_id = ?"
            " WHERE rating_key = ?",
            (arr_id, episode, ",".join(str(i) for i in episodes), old_file, row["rating_key"]),
        )
    return len(rows)


def _evict_unmonitored(conn: sqlite3.Connection, now: str, done: Rekeyed) -> None:
    """Mark evicted each title a booked deletion the arr was never told of names, unless it
    already is; one the map lacks, or a show deletion with no season, is listed instead."""
    rows = conn.execute(
        "SELECT p.audit_id, p.radarr_id, p.sonarr_id, d.media_type, d.season_number"
        " FROM pending_unmonitors p JOIN deleted_media d ON d.audit_id = p.audit_id"
        " ORDER BY p.audit_id"
    ).fetchall()
    for row in rows:
        where = f"pending_unmonitors {row['audit_id']}"
        if row["media_type"] == "movie":
            if row["radarr_id"] is None:
                done.unmatched.append(f"{where} radarr_id=none")
                continue
            movie = _mapped(conn, "radarr", "movie", row["radarr_id"], f"{where} radarr_id",
                            done.unmatched)  # fmt: skip
            if movie is None or movie < 0:
                continue
            if conn.execute(
                "SELECT 1 FROM engine_movies WHERE id = ? AND evicted_at IS NULL", (movie,)
            ).fetchone():
                wanted.mark_evicted(conn, "movie", movie, None, now, audit_id=row["audit_id"])
                done.evicted += 1
            continue
        season = row["season_number"]
        if season is None or row["sonarr_id"] is None:
            done.unmatched.append(f"{where} season={season} sonarr_id={row['sonarr_id']}")
            continue
        series = _mapped(conn, "sonarr", "series", row["sonarr_id"], f"{where} sonarr_id",
                         done.unmatched)  # fmt: skip
        if series is None or series < 0:
            continue
        evicted = conn.execute(
            "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?"
            " AND evicted_at IS NOT NULL",
            (series, season),
        ).fetchone()
        if evicted is None:
            wanted.mark_evicted(conn, "series", series, season, now, audit_id=row["audit_id"])
            done.evicted += 1
