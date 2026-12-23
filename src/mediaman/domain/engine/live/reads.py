"""The read side of the engine API: plain SQL over the ``engine_`` tables, one connection each.

Each function returns the values ``mediaman.domain.engine.api`` declares. A download's ref is
its tracking id. Lists that can be long are read in one pass over an index, and a lookup by
many keys goes in chunks.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from mediaman.domain.engine import state
from mediaman.domain.engine.api import (
    BlockedRelease,
    CalendarEntry,
    EpisodeRef,
    EpisodeState,
    KeptCopy,
    Kind,
    Landing,
    MediaFile,
    Overrides,
    SeasonState,
    Title,
    TitleIds,
    TitleKey,
    TitleState,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.engine.importing.run import KEPT_SQL, WAITS_FOR_A_FIX_SQL
from mediaman.domain.engine.library import namesakes
from mediaman.domain.engine.library.of_others import Other
from mediaman.domain.engine.reasons import plain_reason
from mediaman.domain.engine.state import GRAB_STATES

# A grab in one of the others still holds its episodes or movie.
_ACTIVE = tuple(sorted(GRAB_STATES - {"imported", "failed", "cancelled"}))
_ACTIVE_MARKS = ", ".join("?" for _ in _ACTIVE)
#: Of ``engine_grabs`` g, bound to ``_ACTIVE``: a download something is still to come of, so not
#: one kept only for a video nobody could place.
LIVE_SQL = f"g.state IN ({_ACTIVE_MARKS}) AND NOT {KEPT_SQL}"
#: Whether an episode has aired by the time bound to its ``?``, as ``planner.aired_at`` counts
#: it: a bare date from the end of that day, a timestamp from that moment.
_AIRED = (
    "(CASE WHEN length(trim(e.air_date_utc)) = 10"
    " THEN datetime(trim(e.air_date_utc), '+1 day') ELSE datetime(e.air_date_utc) END <= ?)"
)
# A season is judged by the episodes the source lists now. One it lists no longer, with no file, is
# told apart (``unlisted``), unless it aired of late or is to, as the source may only be behind, or
# is on its way. Of a season it lists nothing of, all are counted.
COUNTED = (
    "NOT (e.gone_from_source_at IS NOT NULL AND e.file_id IS NULL"
    " AND NOT COALESCE(datetime(e.air_date_utc) > datetime(?, '-60 days'), 0)"
    " AND NOT EXISTS (SELECT 1 FROM engine_grab_items d WHERE d.episode_id = e.id AND d.active = 1)"
    " AND EXISTS (SELECT 1 FROM engine_episodes l"
    " WHERE l.series_id = e.series_id AND l.season_number = e.season_number"
    " AND l.gone_from_source_at IS NULL))"
)
# A wanted, aired episode held for review with no file is not missing: nothing searches for it
# until a person settles it, so it keeps no season from being finished. Nobody is asked about one
# that is not wanted, so it counts as any other that is not. Of the show t and its season s.
_HELD = (
    "(t.monitored AND s.monitored AND e.monitored AND e.numbering_review AND e.file_id IS NULL"
    f" AND COALESCE({_AIRED}, 0))"
)
# Of two episodes at one number, only the one the source lists is shown.
_NOT_SHADOWED = (
    "(e.gone_from_source_at IS NULL OR NOT EXISTS (SELECT 1 FROM engine_episodes l"
    " WHERE l.series_id = e.series_id AND l.season_number = e.season_number"
    " AND l.episode_number = e.episode_number AND l.gone_from_source_at IS NULL))"
)
_CHUNK = 500
_TABLE: dict[Kind, str] = {"tv": "engine_series", "movie": "engine_movies"}
# Of a file f, whether the engine downloaded it, and from which indexer.
_FETCHED = "g.id IS NOT NULL AS grabbed, i.name AS indexer"
_FETCHED_FROM = (
    " LEFT JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
    " LEFT JOIN engine_indexers i ON i.id = g.indexer_id"
)
_FILES: dict[Kind, str] = {"tv": "engine_episode_files", "movie": "engine_movie_files"}


def chunks[T](items: Sequence[T]) -> Iterator[Sequence[T]]:
    """*items* in runs short enough to bind in one statement, however low SQLite's limit."""
    for i in range(0, len(items), _CHUNK):
        yield items[i : i + _CHUNK]


def sql_time(moment: datetime) -> str:
    """*moment* in UTC as SQLite's ``datetime()`` writes it, to compare with what it gives."""
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _when(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _day(text: str | None) -> date | None:
    """The date of an ISO time, or of a bare date; None when absent or unreadable."""
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _overrides(profile_id: int | None, raw: str | None) -> Overrides:
    changes: dict[str, object] = {}
    if raw:
        try:
            loaded = json.loads(raw)
        except ValueError:
            loaded = None
        if isinstance(loaded, dict):
            changes = loaded
    terms = changes.get("refused_terms")
    dolby = changes.get("dolby_vision_allowed")
    return Overrides(
        quality_profile_id=profile_id,
        refused_terms=tuple(t for t in terms if isinstance(t, str))
        if isinstance(terms, list)
        else (),
        dolby_vision_allowed=None if dolby is None else bool(dolby),
    )


def _folder(root: str | None, relative: str | None) -> str:
    return "" if root is None or not relative else posixpath.join(root, relative)


_TITLE_SQL = (
    "SELECT t.id, t.tmdb_id, t.title, t.year, t.profile_id, t.profile_overrides, "
    "t.plex_library_id, r.path AS root, t.path AS rel{extra} FROM {table} t "
    "LEFT JOIN engine_root_folders r ON r.id = t.root_folder_id"
)


def _title(kind: Kind, row: sqlite3.Row) -> Title:
    tv = kind == "tv"
    return Title(
        key=TitleKey(kind, row["tmdb_id"]),
        name=row["title"],
        year=row["year"],
        tvdb_id=row["tvdb_id"] if tv else None,
        anime=tv and row["series_type"] == "anime",
        folder=_folder(row["root"], row["rel"]),
        overrides=_overrides(row["profile_id"], row["profile_overrides"]),
        release_date=None if tv else _day(row["release_date"]),
        library_id=row["plex_library_id"],
    )


def _rows(
    conn: sqlite3.Connection, kind: Kind, where: str, params: Sequence[object]
) -> list[sqlite3.Row]:
    extra = ", t.tvdb_id, t.series_type" if kind == "tv" else ", t.release_date"
    sql = _TITLE_SQL.format(extra=extra, table=_TABLE[kind]) + f" WHERE {where}"
    return conn.execute(sql, tuple(params)).fetchall()


def title_for(
    conn: sqlite3.Connection,
    kind: Kind,
    *,
    tmdb_id: int | None = None,
    tvdb_id: int | None = None,
    path: str | None = None,
) -> Title | None:
    """The tracked title whose folder holds *path* (of several, the one with an id given, else
    the deepest), else the one with the id."""
    if path is not None:
        held = _by_path(conn, kind, posixpath.normpath(path))
        named = [
            row
            for row in held
            if row["tmdb_id"] == tmdb_id
            or (kind == "tv" and tvdb_id is not None and row["tvdb_id"] == tvdb_id)
        ]
        if held:
            return _title(kind, (named or held)[0])
    for column, value in (("tmdb_id", tmdb_id), ("tvdb_id", tvdb_id)):
        if value is None or (column == "tvdb_id" and kind != "tv"):
            continue
        rows = _rows(conn, kind, f"t.{column} = ?", (value,))
        if rows:
            return _title(kind, rows[0])
    return None


def _by_path(conn: sqlite3.Connection, kind: Kind, path: str) -> list[sqlite3.Row]:
    """The titles whose folder holds *path*, deepest first."""
    held: list[sqlite3.Row] = []
    for root in conn.execute("SELECT id, path FROM engine_root_folders").fetchall():
        prefix = root["path"].rstrip("/") + "/"
        if not path.startswith(prefix):
            continue
        parts = path[len(prefix) :].split("/")
        relatives = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
        marks = ", ".join("?" for _ in relatives)
        held += _rows(
            conn, kind, f"t.root_folder_id = ? AND t.path IN ({marks})", (root["id"], *relatives)
        )
    return sorted(held, key=lambda row: len(row["rel"]), reverse=True)


# --- States ------------------------------------------------------------------


def states(
    conn: sqlite3.Connection,
    keys: Iterable[TitleKey],
    now: datetime,
    remaining: Mapping[str, int] | None = None,
) -> dict[TitleKey, TitleState]:
    """The state of each tracked title of *keys*.

    *remaining* maps a download's tracking id to the bytes the client still has to fetch;
    a download it does not list counts as not started.
    """
    at = sql_time(now)
    ids: dict[Kind, list[int]] = {"tv": [], "movie": []}
    for key in dict.fromkeys(keys):
        ids[key.kind].append(key.tmdb_id)
    found: dict[TitleKey, TitleState] = {}
    for kind in ("tv", "movie"):
        for chunk in chunks(ids[kind]):
            marks = ", ".join("?" for _ in chunk)
            titles = conn.execute(
                "SELECT id, tmdb_id, year, monitored"
                f"{', evicted_at, file_id' if kind == 'movie' else ''} "
                f"FROM {_TABLE[kind]} WHERE tmdb_id IN ({marks})",
                tuple(chunk),
            ).fetchall()
            by_id = {r["id"]: r for r in titles}
            grabs = _grabs_of(conn, kind, list(by_id), remaining or {})
            seasons = _seasons_of(conn, list(by_id), at) if kind == "tv" else {}
            for title_id, row in by_id.items():
                key = TitleKey(kind, row["tmdb_id"])
                if kind == "tv":
                    shown = _show_state(
                        key, bool(row["monitored"]), seasons[title_id], grabs[title_id]
                    )
                else:
                    shown = _movie_state(key, row, grabs[title_id])
                found[key] = replace(shown, year=row["year"])
    return found


def _grabs_of(
    conn: sqlite3.Connection, kind: Kind, title_ids: list[int], remaining: Mapping[str, int]
) -> dict[int, list[tuple[str, int, int]]]:
    """Per title, its active downloads as (state, size, bytes left)."""
    out: dict[int, list[tuple[str, int, int]]] = defaultdict(list)
    for chunk in chunks(title_ids):
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT g.title_id, g.tracking_id, g.state, COALESCE(g.size_bytes, 0) AS size "
            f"FROM engine_grabs g WHERE g.kind = ? AND g.title_id IN ({marks}) AND {LIVE_SQL}",
            (kind, *chunk, *_ACTIVE),
        ).fetchall()
        for r in rows:
            left = min(max(remaining.get(r["tracking_id"], r["size"]), 0), r["size"])
            out[r["title_id"]].append((r["state"], r["size"], left))
    return defaultdict(list, out)


def _progress(grabs: list[tuple[str, int, int]]) -> int | None:
    if not grabs:
        return None
    size = sum(g[1] for g in grabs)
    return (size - sum(g[2] for g in grabs)) * 100 // size if size > 0 else 0


def _seasons_of(
    conn: sqlite3.Connection, series_ids: list[int], now: str
) -> dict[int, list[tuple[SeasonState, int]]]:
    """Per series, its seasons with the count of wanted aired episodes (``wanted_aired``);
    *now* as ``sql_time`` writes it."""
    out: dict[int, list[tuple[SeasonState, int]]] = defaultdict(list)
    for chunk in chunks(series_ids):
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT s.series_id, s.season_number, s.monitored, s.evicted_at, "
            "COUNT(e.id) AS episodes, "
            f"COALESCE(SUM({_AIRED}), 0) AS aired, "
            "COUNT(e.file_id) AS with_file, "
            f"COALESCE(SUM(e.monitored AND {_AIRED}), 0) AS wanted_aired, "
            f"COALESCE(SUM(e.monitored AND e.file_id IS NULL AND {_AIRED}), 0) AS missing, "
            f"COALESCE(SUM(NOT e.monitored AND e.file_id IS NULL AND {_AIRED}), 0) AS stopped, "
            # Still to be had: missing now, or to air.
            "COALESCE(SUM(e.monitored AND e.file_id IS NULL), 0) AS to_come, "
            f"MIN(CASE WHEN NOT {_AIRED} THEN substr(e.air_date_utc, 1, 10) END) AS next_airing, "
            "(SELECT COUNT(*) FROM engine_episodes e WHERE e.series_id = s.series_id "
            f"AND e.season_number = s.season_number AND {COUNTED} AND {_HELD}) AS held "
            "FROM engine_seasons s JOIN engine_series t ON t.id = s.series_id "
            "LEFT JOIN engine_episodes e "
            "ON e.series_id = s.series_id AND e.season_number = s.season_number "
            f"AND {COUNTED} AND NOT {_HELD} "
            f"WHERE s.series_id IN ({marks}) GROUP BY s.series_id, s.season_number "
            "ORDER BY s.series_id, s.season_number",
            (*[now] * 9, *chunk),
        ).fetchall()
        unlisted = {
            (r["series_id"], r["season_number"]): r
            for r in conn.execute(
                "SELECT e.series_id, e.season_number, COUNT(*) AS episodes, SUM(t.monitored"
                " AND s.monitored AND s.evicted_at IS NULL AND e.monitored"
                " AND NOT e.numbering_review AND e.air_date_utc IS NOT NULL) AS sought"
                " FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id"
                " JOIN engine_seasons s ON s.series_id = e.series_id"
                " AND s.season_number = e.season_number"
                f" WHERE e.series_id IN ({marks}) AND NOT {COUNTED} AND {_NOT_SHADOWED}"
                " GROUP BY e.series_id, e.season_number",
                (*chunk, now),
            )
        }
        for r in rows:
            wanted = bool(r["monitored"])
            stopped = r["stopped"] if wanted else 0
            more = unlisted.get((r["series_id"], r["season_number"]))
            state = SeasonState(
                number=r["season_number"],
                wanted=wanted,
                evicted=r["evicted_at"] is not None,
                episodes=r["episodes"],
                aired=r["aired"],
                with_file=r["with_file"],
                missing=r["missing"] if wanted else 0,
                next_airing=_day(r["next_airing"]),
                stopped=stopped,
                # Worked out, so that an episode a later refresh adds makes it active again.
                active=wanted and not (stopped and not r["to_come"]),
                held=r["held"] if wanted else 0,
                unlisted=more["episodes"] if more else 0,
                sought=more["sought"] if more else 0,
            )
            out[r["series_id"]].append((state, r["wanted_aired"] if wanted else 0))
    return defaultdict(list, out)


def _status(
    wanted_aired: int,
    missing: int,
    wanted: bool,
    has_files: bool,
    grabs: list[tuple[str, int, int]],
    *,
    show: bool,
) -> TitleStatus:
    if wanted_aired and not missing:
        return TitleStatus.IN_LIBRARY
    if show and missing and missing < wanted_aired:
        return TitleStatus.PARTIAL
    if grabs:
        held = all(g[0] == "held" for g in grabs)
        return TitleStatus.NEEDS_ATTENTION if held else TitleStatus.DOWNLOADING
    if wanted:
        return TitleStatus.QUEUED
    return TitleStatus.IN_LIBRARY if has_files else TitleStatus.NOT_WANTED


def _show_state(
    key: TitleKey,
    monitored: bool,
    seasons: list[tuple[SeasonState, int]],
    grabs: list[tuple[str, int, int]],
) -> TitleState:
    shown = tuple(
        s if monitored else replace(s, wanted=False, active=False, missing=0, stopped=0, held=0)
        for s, _ in seasons
    )
    wanted_aired = sum(n for _, n in seasons) if monitored else 0
    missing = sum(s.missing for s in shown)
    status = _status(
        wanted_aired,
        missing,
        any(s.active for s in shown),
        any(s.with_file for s in shown),
        grabs,
        show=True,
    )
    return TitleState(key, status, any(s.evicted for s in shown), _progress(grabs), shown)


def _movie_state(key: TitleKey, row: sqlite3.Row, grabs: list[tuple[str, int, int]]) -> TitleState:
    wanted = bool(row["monitored"])
    has_file = row["file_id"] is not None
    status = _status(int(wanted), int(wanted and not has_file), wanted, has_file, grabs, show=False)
    return TitleState(key, status, row["evicted_at"] is not None, _progress(grabs))


# --- Calendar ------------------------------------------------------------------


def calendar(conn: sqlite3.Connection, start: date, end: date) -> tuple[CalendarEntry, ...]:
    """Wanted episodes airing, and wanted movies released, from *start* to *end* inclusive,
    by date. Wanted is monitored, with its file or without."""
    lo, hi = start.isoformat(), end.isoformat()
    # air_date_utc is a bare date or a timestamp, and either sorts inside its own day, so a range
    # from the first day up to the day after the last takes every time of both and can use the
    # air-date index.
    after = (end + timedelta(days=1)).isoformat()
    episodes = conn.execute(
        "SELECT t.tmdb_id, t.title AS show, e.season_number, e.episode_number, e.title AS name, "
        "substr(e.air_date_utc, 1, 10) AS day "
        "FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id "
        "JOIN engine_seasons s ON s.series_id = e.series_id AND s.season_number = e.season_number "
        "WHERE t.monitored = 1 AND s.monitored = 1 AND e.monitored = 1 "
        f"AND {_NOT_SHADOWED} AND e.air_date_utc >= ? AND e.air_date_utc < ?",
        (lo, after),
    ).fetchall()
    movies = conn.execute(
        "SELECT tmdb_id, title, substr(release_date, 1, 10) AS day FROM engine_movies "
        "WHERE monitored = 1 AND substr(release_date, 1, 10) BETWEEN ? AND ?",
        (lo, hi),
    ).fetchall()
    entries = [
        CalendarEntry(
            TitleKey("tv", r["tmdb_id"]),
            r["show"],
            date.fromisoformat(r["day"]),
            EpisodeRef(r["season_number"], r["episode_number"]),
            r["name"] or "",
        )
        for r in episodes
    ]
    entries += [
        CalendarEntry(TitleKey("movie", r["tmdb_id"]), r["title"], date.fromisoformat(r["day"]))
        for r in movies
    ]
    entries.sort(key=lambda e: (e.date, e.title, e.episode or EpisodeRef(0, 0)))
    return tuple(entries)


# --- Landing ---------------------------------------------------------------------


def kept_copy(
    conn: sqlite3.Connection, grab: sqlite3.Row, other: Other | None = None
) -> KeptCopy | None:
    """What a person is asked of the kept download *grab*, which is of the show *other* where that is
    known; None where it is not kept as it may be another title's, or is shorter than is listed, or
    what it is for is not wanted any more."""
    if grab["state"] != "held" or not grab["in_doubt"] or not _is_wanted(conn, grab["id"]):
        return None
    usable = json.loads(grab["kept_file"] or "{}")
    # Of one short by its length alone nothing is asked once another copy came in.
    if (
        usable.get("by_length")
        and not conn.execute(
            f"SELECT 1 FROM engine_grabs g WHERE g.id = ? AND {WAITS_FOR_A_FIX_SQL}", (grab["id"],)
        ).fetchone()
    ):
        return None
    films = grab["kind"] == "movie"
    there = {
        row[0]
        for row in conn.execute(
            "SELECT COALESCE(e.file_id, m.file_id) FROM engine_grab_items i"
            " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            " LEFT JOIN engine_movies m ON m.id = i.movie_id WHERE i.grab_id = ?"
            " AND COALESCE(e.file_id, m.file_id) IS NOT NULL",
            (grab["id"],),
        )
    } - namesakes.given_up(conn, films=films)
    return KeptCopy(
        ref=grab["tracking_id"],
        file=usable.get("file") or grab["release_title"],
        videos=usable.get("videos", 0),
        size_bytes=usable.get("bytes", 0),
        why=str(grab["last_error"] or "").partition("): ")[2],
        replaces=tuple(sorted(there)),
        pick=_pick_ended(conn, grab),
        other=other.show.label if other and (other.has or other.lacks) else "",
        other_has=bool(other and other.has),
    )


def is_let_go(conn: sqlite3.Connection, ref: str) -> bool:
    """Whether the download *ref* is over with nothing of it used."""
    sql = "SELECT state FROM engine_grabs WHERE tracking_id = ? ORDER BY id DESC LIMIT 1"
    row = conn.execute(sql, (ref,)).fetchone()
    return row is not None and row["state"] in ("cancelled", "failed")


def _pick_ended(conn: sqlite3.Connection, grab: sqlite3.Row) -> str:
    """The name of the picked copy a yes to the kept *grab* ends, as ``actions.use_kept`` ends what
    is on its way for no more than it holds and only waits, or one that waits to be fetched; "" for
    none."""
    # Imported here: that module reads this one.
    from mediaman.domain.engine.search import wishes

    slots = state.grab_slots(conn, grab["id"])
    rows = conn.execute(
        "SELECT g.id, g.release_title FROM engine_grabs g WHERE g.picked AND NOT g.used"
        " AND g.kind = ?"
        f" AND {state.IMPORT_WAITS_SQL} AND EXISTS (SELECT 1 FROM engine_grab_items i"
        " WHERE i.grab_id = g.id AND i.active = 1)",
        (grab["kind"],),
    )
    for row in rows:
        if state.grab_slots(conn, row["id"]) <= slots:
            return str(row["release_title"])
    return wishes.pick_ended(conn, grab["kind"], slots)


def _is_wanted(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Whether the movie, or any of the episodes, a grab was for is wanted."""
    row = conn.execute(
        "SELECT 1 FROM engine_grab_items i LEFT JOIN engine_movies m ON m.id = i.movie_id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " LEFT JOIN engine_series s ON s.id = e.series_id"
        " LEFT JOIN engine_seasons n ON n.series_id = e.series_id"
        "  AND n.season_number = e.season_number"
        " WHERE i.grab_id = ? AND (m.monitored = 1 AND m.evicted_at IS NULL"
        "  OR s.monitored = 1 AND n.monitored = 1 AND n.evicted_at IS NULL AND e.monitored = 1)"
        " LIMIT 1",
        (grab_id,),
    ).fetchone()
    return row is not None


def unasked_upgrades(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    """The id and ref of each download on its way that no title goes for, the latest first: one
    nobody asked for that only takes the place of files, another show's among them, and one that
    may itself be another title's. A file that a person has replaced is there until then, so none
    goes for its copy either, whoever started its search, but where they picked that very release:
    with others it is as ``allowance.is_spared`` says."""
    return [
        (row[0], row[1])
        for row in conn.execute(
            f"SELECT g.id, g.tracking_id FROM engine_grabs g WHERE {LIVE_SQL}"
            " AND (g.unsure = 1 OR g.origin != 'press' AND g.asked = 0 AND NOT EXISTS ("
            "  SELECT 1 FROM engine_grab_items i LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            "  LEFT JOIN engine_movies m ON m.id = i.movie_id WHERE i.grab_id = g.id"
            "  AND i.active = 1 AND COALESCE(e.file_id, m.file_id) IS NULL)"
            "  OR g.picked = 0 AND (SELECT"
            f"  SUM(e.file_id IN ({namesakes.NOT_THERE_SQL})"
            f"   OR m.file_id IN ({namesakes.FILMS_NOT_THERE_SQL})) > 0"
            "  AND 2 * SUM(COALESCE(e.file_id, m.file_id) IS NULL) < COUNT(*)"
            "  FROM engine_grab_items i LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            "  LEFT JOIN engine_movies m ON m.id = i.movie_id"
            "  WHERE i.grab_id = g.id AND i.active = 1))"
            " ORDER BY g.id DESC",
            _ACTIVE,
        )
    ]


def landing_by_disk(conn: sqlite3.Connection) -> dict[str, tuple[Landing, ...]]:
    """By root folder, the active downloads that will land there, with their whole size."""
    by_root: dict[str, list[Landing]] = defaultdict(list)
    unasked = {ref for _, ref in unasked_upgrades(conn)}
    for kind in ("tv", "movie"):
        rows = conn.execute(
            "SELECT g.tracking_id, g.title_id, g.size_bytes, t.tmdb_id, t.title, "
            f"r.path AS root, t.path AS rel FROM engine_grabs g JOIN {_TABLE[kind]} t "
            "ON t.id = g.title_id JOIN engine_root_folders r ON r.id = t.root_folder_id "
            f"WHERE g.kind = ? AND {LIVE_SQL} ORDER BY g.id",
            (kind, *_ACTIVE),
        ).fetchall()
        for r in rows:
            by_root[r["root"]].append(
                Landing(
                    r["tracking_id"],
                    TitleKey(kind, r["tmdb_id"]),
                    r["title"],
                    _folder(r["root"], r["rel"]),
                    r["size_bytes"] or 0,
                    r["tracking_id"] in unasked,
                )
            )
    return {root: tuple(landings) for root, landings in by_root.items()}


# --- Files -------------------------------------------------------------------------


def files_of(
    conn: sqlite3.Connection, key: TitleKey, season: int | None = None
) -> tuple[MediaFile, ...]:
    """The title's files, or one season's, by path.

    Raises UnknownTitle when it is not tracked, and ValueError for a season given for a
    movie or one the show does not have.
    """
    return tuple(sorted(files_by_id(conn, key, season).values(), key=lambda m: m.path))


def files_by_id(
    conn: sqlite3.Connection, key: TitleKey, season: int | None = None
) -> dict[int, MediaFile]:
    """The files ``files_of`` gives, by their row's id."""
    row = conn.execute(
        "SELECT t.id, r.path AS root, t.path AS rel FROM "
        f"{_TABLE[key.kind]} t LEFT JOIN engine_root_folders r ON r.id = t.root_folder_id "
        "WHERE t.tmdb_id = ?",
        (key.tmdb_id,),
    ).fetchone()
    if row is None:
        raise UnknownTitle(f"no title {key}")
    folder = _folder(row["root"], row["rel"])
    if key.kind == "movie":
        if season is not None:
            raise ValueError("a movie has no seasons")
        found = conn.execute(
            f"SELECT f.*, {_FETCHED} FROM engine_movies m"
            f" JOIN engine_movie_files f ON f.id = m.file_id{_FETCHED_FROM} WHERE m.id = ?",
            (row["id"],),
        ).fetchall()
        return {f["id"]: _file(folder, f, ()) for f in found}
    if (
        season is not None
        and conn.execute(
            "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?",
            (row["id"], season),
        ).fetchone()
        is None
    ):
        raise ValueError(f"no season {season} of {key}")
    rows = conn.execute(
        f"SELECT f.*, e.season_number, e.episode_number, {_FETCHED} FROM engine_episodes e"
        f" JOIN engine_episode_files f ON f.id = e.file_id{_FETCHED_FROM} WHERE e.series_id = ?"
        + ("" if season is None else " AND e.season_number = ?"),
        (row["id"],) if season is None else (row["id"], season),
    ).fetchall()
    episodes: dict[int, list[EpisodeRef]] = defaultdict(list)
    files: dict[int, sqlite3.Row] = {}
    for r in rows:
        files[r["id"]] = r
        episodes[r["id"]].append(EpisodeRef(r["season_number"], r["episode_number"]))
    return {i: _file(folder, f, tuple(sorted(episodes[i]))) for i, f in files.items()}


def _file(folder: str, row: sqlite3.Row, episodes: tuple[EpisodeRef, ...]) -> MediaFile:
    return MediaFile(
        path=posixpath.join(folder, row["relative_path"]) if folder else row["relative_path"],
        size_bytes=row["size_bytes"],
        quality=row["quality_name"] or "",
        imported_at=_when(row["added_at"]),
        episodes=episodes,
        release_name=row["release_title"] or "",
        grabbed=bool(row["grabbed"]),
        indexer=row["indexer"] or "",
    )


def imported_at(conn: sqlite3.Connection) -> dict[str, datetime]:
    """When each file the engine tracks was imported, by path; a file whose title has no
    folder yet is left out."""
    found: dict[str, datetime] = {}
    for kind in ("tv", "movie"):
        id_column = "series_id" if kind == "tv" else "movie_id"
        cursor = conn.execute(
            "SELECT r.path AS root, t.path AS rel, f.relative_path, f.added_at "
            f"FROM {_FILES[kind]} f JOIN {_TABLE[kind]} t ON t.id = f.{id_column} "
            "JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.path IS NOT NULL"
        )
        for r in cursor:
            found[posixpath.join(r["root"], r["rel"], r["relative_path"])] = _when(r["added_at"])
    return found


# --- One title, as the admin manages it ---------------------------------------------


def _title_id(conn: sqlite3.Connection, key: TitleKey) -> int:
    row = conn.execute(
        f"SELECT id FROM {_TABLE[key.kind]} WHERE tmdb_id = ?", (key.tmdb_id,)
    ).fetchone()
    if row is None:
        raise UnknownTitle(f"no title {key}")
    return int(row[0])


def episodes(
    conn: sqlite3.Connection, key: TitleKey, now: datetime, season: int | None = None
) -> tuple[EpisodeState, ...]:
    """Each episode of the show, or of one season, by season and number; those the source no
    longer lists are left out, as the season counts leave them out.

    Raises UnknownTitle when it is not tracked, and ValueError for a movie or a season the
    show does not have."""
    if key.kind == "movie":
        raise ValueError("a movie has no episodes")
    series_id = _title_id(conn, key)
    if (
        season is not None
        and conn.execute(
            "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?",
            (series_id, season),
        ).fetchone()
        is None
    ):
        raise ValueError(f"no season {season} of {key}")
    rows = conn.execute(
        "SELECT e.season_number, e.episode_number, e.title, e.air_date_utc, e.file_id,"
        " t.monitored AND s.monitored AND e.monitored AND s.evicted_at IS NULL AS wanted,"
        f" s.evicted_at IS NOT NULL AS evicted, f.quality_name, {_HELD} AS held"
        " FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id"
        " JOIN engine_seasons s ON s.series_id = e.series_id"
        " AND s.season_number = e.season_number"
        " LEFT JOIN engine_episode_files f ON f.id = e.file_id"
        f" WHERE e.series_id = ? AND {_NOT_SHADOWED} AND {COUNTED}"
        + ("" if season is None else " AND e.season_number = ?")
        + " ORDER BY e.season_number, e.episode_number",
        (sql_time(now), series_id, sql_time(now), *(() if season is None else (season,))),
    ).fetchall()
    return tuple(
        EpisodeState(
            episode=EpisodeRef(r["season_number"], r["episode_number"]),
            title=r["title"] or "",
            air_date=_day(r["air_date_utc"]),
            wanted=bool(r["wanted"]),
            evicted=bool(r["evicted"]),
            has_file=r["file_id"] is not None,
            quality=(r["quality_name"] or "") if r["file_id"] is not None else "",
            held=bool(r["wanted"] and r["held"]),
        )
        for r in rows
    )


def blocklist(conn: sqlite3.Connection, key: TitleKey) -> tuple[BlockedRelease, ...]:
    """The releases refused for the title, newest first. Raises UnknownTitle."""
    title_id = _title_id(conn, key)
    return tuple(
        BlockedRelease(
            id=r["id"],
            key=key,
            release_name=r["release_title"],
            indexer=r["indexer"] or "",
            reason=plain_reason(r["reason"] or ""),
            blocked_at=_when(r["created_at"]),
        )
        for r in state.blocklist_of(conn, key.kind, title_id)
    )


def ids_of(conn: sqlite3.Connection, key: TitleKey) -> TitleIds:
    """The title's own row id, its episodes' and its files', as migrate.rekey writes them.
    Raises UnknownTitle."""
    title_id = _title_id(conn, key)
    found: dict[EpisodeRef, int] = {}
    if key.kind == "tv":
        # A number the source dropped and gave again: the episode it lists now wins.
        for r in conn.execute(
            "SELECT id, season_number, episode_number FROM engine_episodes WHERE series_id = ?"
            " ORDER BY gone_from_source_at IS NULL, id",
            (title_id,),
        ):
            found[EpisodeRef(r["season_number"], r["episode_number"])] = r["id"]
    files = {f.path: file_id for file_id, f in files_by_id(conn, key).items()}
    return TitleIds(title_id, found, files)
