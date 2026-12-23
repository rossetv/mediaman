"""Carry mediaman's own rows keyed by Sonarr and Radarr ids over to the engine's ids.

``language_copies`` and ``title_swaps`` name a title by ``service`` and ``arr_id`` (and an
episode, its episodes and the file it replaces by their arr ids); ``pending_unmonitors``
holds deletions the arr was never told of, so it still has them monitored and the migration
copied them as wanted. Once the engine takes over, ``rekey`` rewrites the first two through
``arr_id_map`` and marks the titles of the third evicted, so the engine does not download
again what was deleted. ``service`` keeps its value and now says the kind: ``radarr`` a
movie, ``sonarr`` a series. ``pending_unmonitors`` itself is left as it is, for the arrs
should the switch be rolled back.

It runs once, when the engine is switched on, once an app still set up has had its library
brought in (``shared.arr_move``). While one is set up it refuses over a swap that holds
something in the arr: a download sent, or the old file held by a safety link. Only a version
of mediaman that still works through the arrs can finish those. With no app set up nothing
ever will, so such a swap is put back to be tried again, and an old file it holds apart is put
back where its name is empty and mediaman did not delete the title. A swap waiting or to be tried again and a title still to be marked to
refuse Dolby Vision are carried over like the rest. So is a language copy asked for: no row
records its download in the arr, which the arr finishes on its own, and the copy settles
from what Plex then holds. A run after one that finished changes nothing.
A row whose id the map lacks is kept, its id negated so that it never names an engine row,
listed in what comes back, and ended where it still waited for something.

``undo_rekey`` turns the rows back to arr ids through the same map, for a rollback to the
arrs, clears the mark so that the next start switched on carries them over again, and lets
the library be refreshed from the arrs before then. A swap the engine was downloading for
is put back to be tried again, through the arr: with the engine off nothing would follow
that download, and the engine keeps the old file until the new one is in. The engine's
download itself goes on in the download client, so each one still going is listed for
someone to cancel there before the engine is switched on again, which would import it. An engine id the
map lacks (a title the engine added itself) is negated and listed. The titles evicted for booked deletions stay evicted: the arrs have
their own record of those.

A negated id means one thing in each state, as the run that made it left it: carried over,
an arr id the map lacked; turned back, an engine id the map lacked. So each run turns the
other's negations back as they were, and a rollback done twice gives back the same ids.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field

from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.library import wanted
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.state import own_transaction
from mediaman.platform.db.engine_schema import SWITCHED_ON_KEY
from mediaman.shared.arr_move import arr_is_configured, library_still_in_arr

logger = logging.getLogger(__name__)

#: The ``engine_meta`` key set, with the time, by the run that rewrote the rows.
REKEYED_KEY = "arr_rekeyed_at"

# Swap steps not over, and those of them that have sent a download.
_SWAP_NOT_OVER = ("looking", "downloading", "replacing", "waiting", "retry")
_SWAP_SENT = ("downloading", "replacing")
# The engine grab states a download is over in.
_GRAB_OVER = ("imported", "failed", "cancelled")
# How many swaps a refusal names before it counts the rest.
_NAMED = 3
# A swap's reason once it is ended because no engine row is known for its title.
_NOT_CARRIED = (
    "mediaman couldn’t match this to a title in its library, so it stopped looking for another"
    " copy."
)
# A swap's reason once the engine's download for it is let go, as the swaps word a retry.
_NOT_FOLLOWED = "The download didn’t finish. mediaman tries again every day."
_TITLE_KIND = {"radarr": "movie", "sonarr": "series"}
_FILE_KIND = {"radarr": "moviefile", "sonarr": "episodefile"}


class RekeyRefused(RuntimeError):
    """A precondition does not hold; nothing was changed."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Rekeyed:
    """What a run did. *unmatched* names each id the map lacked, as ``table key column=id``;
    *old_files_gone* counts the finished swaps whose replaced file, gone since, was negated
    without being listed. *grabs* are the active grabs of every title a booked deletion
    evicted, in this run or an earlier one, and still evicted, for the caller to cancel."""

    already_done: bool = False
    rows: dict[str, int] = field(default_factory=dict)
    evicted: int = 0
    unmatched: list[str] = field(default_factory=list)
    old_files_gone: int = 0
    grabs: list[int] = field(default_factory=list)
    #: The library section and folder of each old file put back, for Plex to scan.
    put_back: list[tuple[str | None, str]] = field(default_factory=list)


def problems(conn: sqlite3.Connection) -> list[str]:
    """Why the rows cannot be carried over now, in plain words; empty when they can."""
    found = []
    names = _holding(conn) if arr_is_configured(conn) else []
    if names:
        shown = ", ".join(names[:_NAMED]) + (
            f" and {len(names) - _NAMED} more" if len(names) > _NAMED else ""
        )
        found.append(
            f"{len(names)} swaps for another copy hold a download through Radarr or Sonarr, or"
            f" the old file ({shown}). They cannot be cancelled: go back to the previous version"
            " of mediaman, run it with MEDIAMAN_ENGINE not set to on until they finish, then"
            " upgrade"
        )
    if _has_rows(conn) and library_still_in_arr(conn):
        found.append(
            "not everything in Sonarr and Radarr has been brought into mediaman. Bring the rest"
            " in under Settings, Overview, or remove their saved addresses and keys there"
        )
    return found


def blocked(conn: sqlite3.Connection) -> bool:
    """Whether the rows are not carried over yet and cannot be now."""
    return not _finished(conn) and bool(problems(conn))


_HOLDING = (
    f"step IN ({', '.join('?' * len(_SWAP_NOT_OVER))}) AND (step IN"
    f" ({', '.join('?' * len(_SWAP_SENT))}) OR download_id IS NOT NULL OR safety_link IS NOT NULL)"
)


def _holding(conn: sqlite3.Connection) -> list[str]:
    """The names of the swaps holding a download sent, or the old file by a safety link,
    which a change of keys would lose track of."""
    return [
        row[0]
        for row in conn.execute(
            f"SELECT name FROM title_swaps WHERE {_HOLDING} ORDER BY name",
            (*_SWAP_NOT_OVER, *_SWAP_SENT),
        )
    ]


def _retry_held(conn: sqlite3.Connection) -> None:
    """Put each swap holding something back to be tried again, as what it waits for will not
    be followed."""
    conn.execute(
        "UPDATE title_swaps SET step = 'retry', reason = ?, release = NULL,"
        f" download_id = NULL, grabbed_at = NULL, command_id = NULL WHERE {_HOLDING}",
        (_NOT_FOLLOWED, *_SWAP_NOT_OVER, *_SWAP_SENT),
    )


def _end_unmatched(conn: sqlite3.Connection, now: str) -> None:
    """End each swap and language copy still waiting whose title the map lacked."""
    unmatched = f"arr_id < 0 AND step IN ({', '.join('?' * len(_SWAP_NOT_OVER))})"
    for name, link in conn.execute(
        f"SELECT name, safety_link FROM title_swaps WHERE {unmatched} AND safety_link IS NOT NULL",
        _SWAP_NOT_OVER,
    ).fetchall():
        logger.warning("the swap of %s is ended; its old file stays held at %s", name, link)
    conn.execute(
        "UPDATE title_swaps SET step = 'not_in_arr', reason = ?, release = NULL,"
        " download_id = NULL, grabbed_at = NULL, command_id = NULL, updated_at = ?"
        f" WHERE {unmatched}",
        (_NOT_CARRIED, now, *_SWAP_NOT_OVER),
    )
    conn.execute(
        "UPDATE language_copies SET state = 'gone', done_at = ?"
        " WHERE arr_id < 0 AND state IN ('asked', 'lacks')",
        (now,),
    )


def rekey(conn: sqlite3.Connection, *, now: str) -> Rekeyed:
    """Carry the rows over, once; see the module note. Raises RekeyRefused, changing
    nothing, when ``problems`` finds any. Commits on its own: call with no transaction open."""
    done = Rekeyed()
    if _finished(conn):
        done.already_done = True
        # A crash after the run but before the caller cancelled them leaves them going.
        done.grabs = _grabs(conn, _booked(conn, Rekeyed()))
        return done
    found = problems(conn)
    if found:
        raise RekeyRefused(found)
    # Each eviction commits on its own and skips a title already evicted, so a run cut short
    # here does them again harmlessly; the grabs are read afresh for every title, so its
    # grabs are handed back all the same.
    booked = _booked(conn, done)
    _evict(conn, booked, now, done)
    done.grabs = _grabs(conn, booked)
    if not arr_is_configured(conn):
        # Imported here: the swaps import this module.
        from mediaman.domain.media_actions import swap as swaps

        done.put_back = swaps.give_back_held(conn)
    with own_transaction(conn):
        if _finished(conn):
            done.already_done = True
            return done
        done.rows["language_copies"] = _language_copies(conn, done.unmatched)
        done.rows["title_swaps"] = _title_swaps(conn, done)
        _end_unmatched(conn, now)
        if not arr_is_configured(conn):
            _retry_held(conn)
        conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, ?)", (REKEYED_KEY, now))
    for line in done.unmatched:
        logger.warning("no engine row for %s; the row is kept and names nothing", line)
    return done


@dataclass
class Unkeyed:
    """What ``undo_rekey`` did: *not_rekeyed* when the rows were never carried over, so
    none was changed; else each table's row count, and each engine id the map lacked.
    *switch_cleared* when the engine no longer counts as ever switched on, so the library
    may be refreshed from the arrs again. *retried* names the swaps the engine was
    downloading for, put back to be tried again; *downloads* names each of their engine
    downloads still going, as ``swap: release (download client job id)``."""

    not_rekeyed: bool = False
    rows: dict[str, int] = field(default_factory=dict)
    unmatched: list[str] = field(default_factory=list)
    switch_cleared: bool = False
    retried: list[str] = field(default_factory=list)
    downloads: list[str] = field(default_factory=list)


ENGINE_ON = "the engine is switched on; set MEDIAMAN_ENGINE to shadow or off and restart first"


def undo_rekey(conn: sqlite3.Connection, *, refuse_on: bool = True) -> Unkeyed:
    """Turn the rows ``rekey`` carried over back to arr ids, clear its mark and the note
    that the engine was switched on; see the module note. Commits on its own: call with no
    transaction open. *refuse_on* False is for a dry run on a copy of the database.

    Raises:
        RekeyRefused, changing nothing: *refuse_on* and the engine is switched on, which
            would read the rows by engine ids meanwhile and carry them over again at its
            next start.
    """
    done = Unkeyed()
    if refuse_on and engine_mode() == "on":
        raise RekeyRefused([ENGINE_ON])
    with own_transaction(conn):
        done.switch_cleared = (
            conn.execute("DELETE FROM engine_meta WHERE key = ?", (SWITCHED_ON_KEY,)).rowcount > 0
        )
        if not _finished(conn):
            done.not_rekeyed = True
            return done
        done.retried = _holding(conn)
        done.downloads = _engine_downloads(conn)
        _retry_held(conn)
        done.rows["language_copies"] = _unkey_language_copies(conn, done.unmatched)
        done.rows["title_swaps"] = _unkey_title_swaps(conn, done.unmatched)
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (REKEYED_KEY,))
    return done


def _engine_downloads(conn: sqlite3.Connection) -> list[str]:
    """The engine downloads still going for the swaps that hold one, each as ``swap:
    release``, with the download client's job id where it has one."""
    return [
        f"{name}: {release}" + (f" (download client job {job})" if job else "")
        for name, release, job in conn.execute(
            "SELECT s.name, g.release_title, g.client_job_id"
            f" FROM (SELECT name, download_id FROM title_swaps WHERE {_HOLDING}) s"
            " JOIN engine_grabs g ON g.tracking_id = s.download_id"
            f" WHERE g.state NOT IN ({', '.join('?' * len(_GRAB_OVER))}) ORDER BY s.name, g.id",
            (*_SWAP_NOT_OVER, *_SWAP_SENT, *_GRAB_OVER),
        )
    ]


def _arr_id(
    conn: sqlite3.Connection,
    service: str,
    arr_kind: str,
    engine: int | None,
    where: str,
    unmatched: list[str] | None,
) -> int | None:
    """The arr id of an engine id, as the map gives it: one only, else negated and noted
    (in *unmatched*, unless it is None)."""
    if engine is None:
        return None
    if engine < 0:
        return -engine
    rows = conn.execute(
        "SELECT arr_id FROM arr_id_map WHERE service = ? AND arr_kind = ? AND engine_id = ?",
        (service, arr_kind, engine),
    ).fetchall()
    if len(rows) == 1:
        return int(rows[0][0])
    if unmatched is not None:
        unmatched.append(f"{where}={engine}")
    return -engine


def _unkey_language_copies(conn: sqlite3.Connection, unmatched: list[str]) -> int:
    rows = conn.execute(
        "SELECT id, service, arr_id, episode_id FROM language_copies ORDER BY id"
    ).fetchall()
    for row in rows:
        service, where = row["service"], f"language_copies {row['id']}"
        arr_id = _arr_id(
            conn, service, _TITLE_KIND[service], row["arr_id"], f"{where} arr_id", unmatched
        )
        episode = _arr_id(conn, "sonarr", "episode", row["episode_id"], f"{where} episode_id",
                          unmatched)  # fmt: skip
        conn.execute(
            "UPDATE language_copies SET arr_id = ?, episode_id = ? WHERE id = ?",
            (arr_id, episode, row["id"]),
        )
    return len(rows)


def _unkey_title_swaps(conn: sqlite3.Connection, unmatched: list[str]) -> int:
    rows = conn.execute(
        "SELECT rating_key, service, arr_id, episode_id, episode_ids, old_file_id"
        " FROM title_swaps ORDER BY rating_key"
    ).fetchall()
    for row in rows:
        service, where = row["service"], f"title_swaps {row['rating_key']}"
        arr_id = _arr_id(
            conn, service, _TITLE_KIND[service], row["arr_id"], f"{where} arr_id", unmatched
        )
        episode = _arr_id(conn, "sonarr", "episode", row["episode_id"], f"{where} episode_id",
                          unmatched)  # fmt: skip
        episodes = [
            _arr_id(conn, "sonarr", "episode", int(i), f"{where} episode_ids", unmatched)
            for i in str(row["episode_ids"] or "").split(",")
            if i.strip()
        ]
        # As when carried over, a replaced file long gone is not a miss.
        old_file = _arr_id(conn, service, _FILE_KIND[service], row["old_file_id"], where, None)
        conn.execute(
            "UPDATE title_swaps SET arr_id = ?, episode_id = ?, episode_ids = ?, old_file_id = ?"
            " WHERE rating_key = ?",
            (arr_id, episode, ",".join(str(i) for i in episodes), old_file, row["rating_key"]),
        )
    return len(rows)


def _finished(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (REKEYED_KEY,)).fetchone()
        is not None
    )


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
    """The engine id of an arr id, as the map gives it, else negated and noted."""
    if arr_id is None:
        return None
    if arr_id < 0:
        return -arr_id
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


def _title_swaps(conn: sqlite3.Connection, done: Rekeyed) -> int:
    unmatched = done.unmatched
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
        # A finished swap's replaced file is gone, so the map rarely has it: not a miss.
        gone: list[str] = []
        old_file = _mapped(conn, service, _FILE_KIND[service], row["old_file_id"],
                           f"{where} old_file_id", gone)  # fmt: skip
        done.old_files_gone += len(gone)
        conn.execute(
            "UPDATE title_swaps SET arr_id = ?, episode_id = ?, episode_ids = ?, old_file_id = ?"
            " WHERE rating_key = ?",
            (arr_id, episode, ",".join(str(i) for i in episodes), old_file, row["rating_key"]),
        )
    return len(rows)


def _booked(conn: sqlite3.Connection, done: Rekeyed) -> list[tuple[str, int, int | None, int]]:
    """Each title a booked deletion the arr was never told of names, as (kind, engine id,
    season, audit id). The title is found by its arr id through the map, else by the TMDB or
    TVDB id the deletion recorded; a deletion found neither way, or with no record of what
    was deleted, is listed in *done* instead."""
    rows = conn.execute(
        "SELECT p.audit_id, p.radarr_id, p.sonarr_id, d.audit_id AS recorded, d.media_type,"
        " d.season_number, d.tmdb_id, d.tvdb_id FROM pending_unmonitors p"
        " LEFT JOIN deleted_media d ON d.audit_id = p.audit_id ORDER BY p.audit_id"
    ).fetchall()
    found = []
    for row in rows:
        where = f"pending_unmonitors {row['audit_id']}"
        if row["recorded"] is None:
            done.unmatched.append(
                f"{where} radarr_id={row['radarr_id']} sonarr_id={row['sonarr_id']}"
                " with no record of what was deleted"
            )
            continue
        movie = row["media_type"] == "movie"
        if movie:
            title = _title(conn, "radarr", "movie", row["radarr_id"], "engine_movies",
                           "tmdb_id", row["tmdb_id"])  # fmt: skip
        else:
            title = _title(conn, "sonarr", "series", row["sonarr_id"], "engine_series",
                           "tvdb_id", row["tvdb_id"])  # fmt: skip
        season = row["season_number"]
        if title is None or (not movie and season is None):
            done.unmatched.append(
                f"{where} radarr_id={row['radarr_id']} sonarr_id={row['sonarr_id']}"
                f" tmdb_id={row['tmdb_id']} tvdb_id={row['tvdb_id']} season={season}"
            )
            continue
        found.append(("movie" if movie else "series", title, None if movie else season,
                      row["audit_id"]))  # fmt: skip
    return found


def _evict(
    conn: sqlite3.Connection,
    booked: list[tuple[str, int, int | None, int]],
    now: str,
    done: Rekeyed,
) -> None:
    """Mark evicted each title of *booked*, unless it already is."""
    for kind, title, season, audit_id in booked:
        if kind == "movie":
            evicted = conn.execute(
                "SELECT 1 FROM engine_movies WHERE id = ? AND evicted_at IS NOT NULL", (title,)
            ).fetchone()
        else:
            evicted = conn.execute(
                "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?"
                " AND evicted_at IS NOT NULL",
                (title, season),
            ).fetchone()
        if evicted is None:
            wanted.mark_evicted(conn, kind, title, season, now, audit_id=audit_id)
            done.evicted += 1


def _grabs(conn: sqlite3.Connection, booked: list[tuple[str, int, int | None, int]]) -> list[int]:
    """The active grabs of the movies and seasons of *booked* still evicted by their booked
    deletion: one wanted again since is not to be stopped."""
    found: set[int] = set()
    for kind, title, season, audit_id in booked:
        if kind == "movie":
            rows = conn.execute(
                "SELECT i.grab_id FROM engine_grab_items i JOIN engine_movies m ON m.id = i.movie_id"
                " WHERE i.active = 1 AND m.id = ? AND m.evicted_at IS NOT NULL"
                " AND m.evicted_by_audit_id = ?",
                (title, audit_id),
            )
        else:
            rows = conn.execute(
                "SELECT i.grab_id FROM engine_grab_items i"
                " JOIN engine_episodes e ON e.id = i.episode_id"
                " JOIN engine_seasons s ON s.series_id = e.series_id"
                " AND s.season_number = e.season_number"
                " WHERE i.active = 1 AND e.series_id = ? AND e.season_number = ?"
                " AND s.evicted_at IS NOT NULL AND s.evicted_by_audit_id = ?",
                (title, season, audit_id),
            )
        found.update(r[0] for r in rows)
    return sorted(found)


def _title(
    conn: sqlite3.Connection,
    service: str,
    arr_kind: str,
    arr_id: int | None,
    table: str,
    column: str,
    own_id: int | None,
) -> int | None:
    if arr_id is not None:
        engine = id_map.engine_id(conn, service, arr_kind, arr_id)
        if engine is not None:
            return engine
    if own_id is None:
        return None
    row = conn.execute(f"SELECT id FROM {table} WHERE {column} = ?", (own_id,)).fetchone()
    return None if row is None else int(row[0])
