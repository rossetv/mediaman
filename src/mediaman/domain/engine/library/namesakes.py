"""The shows of one name: which they are, and the files of one that lie under another.

Two shows are namesakes when their names are the same once folded, a year or a country in brackets
aside. Those in the library are found among its titles; those outside it are learned from the
metadata source with a title's refresh, and kept with what tells their episodes apart. Both are
kept in ``engine_meta``, one row for a series, so a search reads one row and no title is compared
with every other.

``look_over`` finds the files whose release name proves them another show's (``decide.whose``),
however they came in. Such a file counts as no file: the right copy is searched for as a missing
one is, and replaces it when it is imported; until then it stays. Where there is a doubt nothing
is done until a person settles it.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import Any

from mediaman.domain.engine.decide.whose import (
    Place,
    Says,
    Show,
    Told,
    name_of,
    runs_as,
    whose_name,
)
from mediaman.domain.engine.importing.sample import NotAVideo, RuntimeReader, read_runtime
from mediaman.domain.engine.library import store
from mediaman.domain.engine.release.parse_tv import parse_series
from mediaman.domain.engine.state import own_transaction

logger = logging.getLogger(__name__)

_KEY = "namesakes:"
#: The most files whose length one look reads; the rest wait for the next.
READS_PER_LOOK = 20

# What is known of a file of another show (engine_episode_files.other_show_state).
#: The right copy is looked for, and replaces it.
REPLACE = "replace"
#: The other show is in the library without this episode: a person says what is done.
LACKS = "lacks"
#: Its name says another show, its length this one: a person says what is done.
LENGTH = "length"
#: A person wants it replaced, and a person wants it kept.
ASKED, KEPT = "asked", "kept"
#: The files that count as none.
NOT_THERE = (REPLACE, ASKED)
_IN_DOUBT = (LACKS, LENGTH)
NOT_THERE_SQL = "SELECT id FROM engine_episode_files WHERE other_show_state IN ('replace', 'asked')"


# --- Which shows are namesakes --------------------------------------------


def _kept(conn: sqlite3.Connection, series_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"{_KEY}{series_id}",)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def _keep(conn: sqlite3.Connection, series_id: int, kept: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (f"{_KEY}{series_id}", json.dumps(kept, ensure_ascii=False)),
    )


def show_of(series: sqlite3.Row, episodes: Iterable[sqlite3.Row]) -> Show:
    """A series of the library with its *episodes*, as ``whose`` compares shows."""
    told: dict[Place, Told] = {}
    for e in episodes:
        place = (e["season_number"], e["episode_number"])
        # A number the source dropped and gave again: the episode it lists now wins.
        if place not in told or e["gone_from_source_at"] is None:
            told[place] = Told(e["title"], e["air_date_utc"], e["runtime_minutes"])
    return Show(
        title=series["title"],
        year=series["year"],
        minutes=series["runtime_minutes"],
        episodes=told,
        tmdb_id=series["tmdb_id"],
        tvdb_id=series["tvdb_id"],
        imdb_id=series["imdb_id"],
        series_id=series["id"],
    )


def load_show(conn: sqlite3.Connection, series_id: int) -> Show | None:
    series = store.get_series(conn, series_id)
    return None if series is None else show_of(series, store.list_episodes(conn, series_id))


def namesakes(conn: sqlite3.Connection, series_id: int) -> tuple[Show, ...]:
    """The other shows of the series' name, those in the library first."""
    kept = _kept(conn, series_id)
    here = [show for i in kept.get("library", ()) if (show := load_show(conn, i)) is not None]
    held = {show.tmdb_id for show in here}
    return (*here, *(s for s in map(_told, kept.get("others", ())) if s.tmdb_id not in held))


def _told(other: dict[str, Any]) -> Show:
    episodes = {(s, n): Told(title, aired, m) for s, n, title, aired, m in other["episodes"]}
    ids = (other[k] for k in ("tmdb_id", "tvdb_id", "imdb_id"))
    return Show(other["title"], other["year"], other["minutes"], episodes, *ids)


def learned(conn: sqlite3.Connection, series_id: int) -> tuple[str | None, dict[int, Any]]:
    """When the source was last asked for the series' namesakes, and those it gave that the
    library lacks, as they are kept, by TMDB id."""
    kept = _kept(conn, series_id)
    return kept.get("asked"), {other["tmdb_id"]: other for other in kept.get("others", ())}


def as_kept(show: Show, *, ended: bool) -> dict[str, Any]:
    """*show*, which the library lacks, as ``learn`` keeps it."""
    return {
        "tmdb_id": show.tmdb_id,
        "tvdb_id": show.tvdb_id,
        "imdb_id": show.imdb_id,
        "title": show.title,
        "year": show.year,
        "minutes": show.minutes,
        "ended": ended,
        "episodes": [[*place, t.title, t.aired, t.minutes] for place, t in show.episodes.items()],
    }


def learn(
    conn: sqlite3.Connection, series_id: int, others: Sequence[dict[str, Any]], now: str
) -> None:
    """Keep what the source gave of the series' namesakes outside the library, and find those in
    it, which a title just added may be the first of."""
    kept = _kept(conn, series_id)
    _keep(conn, series_id, {**kept, "asked": now, "others": list(others)})
    link(conn)


def link(conn: sqlite3.Connection) -> list[int]:
    """Note which shows of the library share a name; returns every series with a namesake, in the
    library or outside it. Writes only what changed."""
    named: dict[str, list[int]] = defaultdict(list)
    for row in conn.execute("SELECT id, title FROM engine_series ORDER BY id"):
        named[name_of(row["title"])].append(row["id"])
    kept = {
        int(key.removeprefix(_KEY)): json.loads(value)
        for key, value in conn.execute(
            "SELECT key, value FROM engine_meta WHERE key >= ? AND key < ?",
            (_KEY, _KEY[:-1] + ";"),
        )
    }
    found = []
    for same in named.values():
        for series_id in same:
            was = kept.get(series_id, {})
            library = [i for i in same if i != series_id]
            if was.get("library", []) != library:
                _keep(conn, series_id, {**was, "library": library})
            if library or was.get("others"):
                found.append(series_id)
    return found


# --- Files of another show ------------------------------------------------


def look_over(
    conn: sqlite3.Connection,
    *,
    read: RuntimeReader = read_runtime,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """Look at the files of every show with a namesake, by their stored release names, and note
    those of another show; returns how many are new. A file newly found has its length read, at
    most ``READS_PER_LOOK`` in one look. Where no show has a namesake no file is looked at."""
    with own_transaction(conn):
        shows = link(conn)
    new = 0
    for series_id in shows:
        if should_stop() or new >= READS_PER_LOOK:
            break
        new += _look_at(conn, series_id, read, READS_PER_LOOK - new)
    return new


def _look_at(conn: sqlite3.Connection, series_id: int, read: RuntimeReader, reads: int) -> int:
    series = store.get_series(conn, series_id)
    ours = load_show(conn, series_id)
    others = namesakes(conn, series_id)
    if series is None or ours is None or not others:
        return 0
    files: dict[int, tuple[sqlite3.Row, list[Place]]] = {}
    for row in conn.execute(
        "SELECT f.*, e.season_number, e.episode_number FROM engine_episodes e"
        " JOIN engine_episode_files f ON f.id = e.file_id WHERE e.series_id = ?",
        (series_id,),
    ):
        files.setdefault(row["id"], (row, []))[1].append(
            (row["season_number"], row["episode_number"])
        )
    folder = store.get_title_path(conn, "series", series_id)
    new = 0
    for file_id, (row, places) in files.items():
        was = row["other_show_state"]
        if was in (ASKED, KEPT) or not row["release_title"]:
            continue
        parsed = parse_series(row["release_title"], series["series_type"])
        found = whose_name(parsed, ours, places, others)
        if found.says is not Says.OTHER or found.other is None:
            if was:
                _note(conn, file_id, None, None)
            continue
        other = found.other
        theirs = {(s, n) for s in parsed.seasons for n in parsed.episodes} or set(places)
        now = REPLACE if _has_its_own(conn, other, theirs) else LACKS
        if was is None:
            if new >= reads:
                continue
            path = None if folder is None else Path(folder, row["relative_path"])
            if path is None or not os.path.isfile(path):
                continue  # its disk may be away: it is looked at again
            new += 1
            if runs_as(_length(read, path), ours, places, other, theirs) is Says.OURS:
                now = LENGTH
            logger.info("%s is of %s, not %s", row["release_title"], other.label, ours.label)
        elif was == LENGTH:
            continue
        if (now, other.label) != (was, row["other_show"]):
            _note(conn, file_id, other.label, now)
    return new


def _length(read: RuntimeReader, path: Path) -> float | None:
    try:
        return read(path)
    except NotAVideo:
        return None


def _has_its_own(conn: sqlite3.Connection, other: Show, places: Collection[Place]) -> bool:
    """Whether the other show misses nothing if the file goes: it is not in the library, or has a
    file of its own of each episode."""
    if other.series_id is None:
        return True
    held = {
        (r[0], r[1])
        for r in conn.execute(
            "SELECT e.season_number, e.episode_number FROM engine_episodes e"
            " JOIN engine_episode_files f ON f.id = e.file_id"
            " WHERE e.series_id = ? AND f.other_show_state IS NULL",
            (other.series_id,),
        )
    }
    return held.issuperset(places)


def _note(conn: sqlite3.Connection, file_id: int, show: str | None, how: str | None) -> None:
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_episode_files SET other_show = ?, other_show_state = ? WHERE id = ?",
            (show, how, file_id),
        )


def not_there(conn: sqlite3.Connection) -> frozenset[int]:
    """The ids of the files that count as none, being another show's."""
    return frozenset(row[0] for row in conn.execute(NOT_THERE_SQL))


def files_of_others(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The episodes whose file is another show's, for an admin, by show and number. ``wanted`` says
    whether the right copy is searched for."""
    return conn.execute(
        "SELECT f.id AS file_id, f.other_show, f.other_show_state, f.release_title,"
        " s.id AS series_id, s.title AS series_title, e.season_number, e.episode_number, e.title,"
        " s.monitored AND n.monitored AND n.evicted_at IS NULL AND e.monitored"
        "  AND NOT e.numbering_review AS wanted"
        " FROM engine_episode_files f JOIN engine_episodes e ON e.file_id = f.id"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE f.other_show_state IN ('replace', 'asked', 'lacks', 'length')"
        " ORDER BY s.title, s.id, e.season_number, e.episode_number"
    ).fetchall()


def settle(conn: sqlite3.Connection, file_id: int, *, replace: bool) -> None:
    """A person says what is done with a file that is another show's: the right copy replaces it,
    or it stays and is not asked about again. Raises LookupError when it is no such file."""
    with own_transaction(conn):
        changed = conn.execute(
            "UPDATE engine_episode_files SET other_show_state = ? WHERE id = ?"
            " AND other_show_state IN ('replace', 'asked', 'lacks', 'length')",
            (ASKED if replace else KEPT, file_id),
        ).rowcount
    if not changed:
        raise LookupError(f"file {file_id} is not known to be another show's")
