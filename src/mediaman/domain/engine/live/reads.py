"""The read side of the engine API: plain SQL over the ``engine_`` tables, one connection each.

Each function returns the values ``mediaman.domain.engine.api`` declares. A download's ref is
its tracking id. Lists that can be long are read in one pass over an index, and a lookup by
many keys goes in chunks.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from mediaman.domain.engine.api import (
    CalendarEntry,
    EpisodeRef,
    EpisodeState,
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
from mediaman.domain.engine.library import namesakes, presence
from mediaman.domain.engine.library.wanted import LOOKED_FOR
from mediaman.domain.engine.state import GRAB_STATES

# A grab in one of the others still holds its episodes or movie.
_ACTIVE = tuple(sorted(GRAB_STATES - {"imported", "failed", "cancelled"}))
_ACTIVE_MARKS = ", ".join("?" for _ in _ACTIVE)
#: Of ``engine_grabs`` g, bound to ``_ACTIVE``: a download something is still to come of.
LIVE_SQL = f"g.state IN ({_ACTIVE_MARKS})"
#: Whether an episode has aired by the time bound to its ``?``, as ``planner.aired_at`` counts
#: it: a bare date from the end of that day, a timestamp from that moment.
_AIRED = (
    "(CASE WHEN length(trim(e.air_date_utc)) = 10"
    " THEN datetime(trim(e.air_date_utc), '+1 day') ELSE datetime(e.air_date_utc) END <= ?)"
)
# A season is judged by the episodes the source lists now. One it lists no longer, with no file, is
# told apart (``unlisted``), unless it is on its way, or is still looked for and aired of late or is
# to. Of a season it lists nothing of, all are counted.
COUNTED = (
    "NOT (e.gone_from_source_at IS NOT NULL AND e.file_id IS NULL"
    f" AND NOT (COALESCE(datetime(e.air_date_utc) > datetime(?, '-60 days'), 0) AND {LOOKED_FOR})"
    " AND NOT EXISTS (SELECT 1 FROM engine_grab_items d WHERE d.episode_id = e.id AND d.active = 1)"
    " AND EXISTS (SELECT 1 FROM engine_episodes l"
    " WHERE l.series_id = e.series_id AND l.season_number = e.season_number"
    " AND l.gone_from_source_at IS NULL))"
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
    "t.plex_library_id, t.root_folder_id, r.path AS root, t.path AS rel{extra} FROM {table} t "
    "LEFT JOIN engine_root_folders r ON r.id = t.root_folder_id"
)


def _away_from_home(kind: Kind) -> str:
    """The files of *kind*, as f, that have a place of their own, with their title, as t."""
    column = "series_id" if kind == "tv" else "movie_id"
    return (
        f"{_FILES[kind]} f JOIN {_TABLE[kind]} t ON t.id = f.{column}"
        " AND (f.root_folder_id IS NOT NULL OR f.folder IS NOT NULL)"
    )


def _elsewhere(
    conn: sqlite3.Connection, kind: Kind, title_id: int | None = None
) -> list[sqlite3.Row]:
    """The folders, by title id and root folder id, that have files of a title and are not its
    own."""
    return conn.execute(
        "SELECT DISTINCT t.id AS title_id, r.id AS root_folder_id, r.path AS root,"
        f" COALESCE(f.folder, t.path) AS rel FROM {_away_from_home(kind)}"
        " JOIN engine_root_folders r ON r.id = COALESCE(f.root_folder_id, t.root_folder_id)"
        " WHERE (r.id IS NOT t.root_folder_id OR COALESCE(f.folder, t.path) IS NOT t.path)"
        + ("" if title_id is None else " AND t.id = ?")
        + " ORDER BY r.id, rel",
        () if title_id is None else (title_id,),
    ).fetchall()


def _title(kind: Kind, row: sqlite3.Row, others: Sequence[sqlite3.Row] = ()) -> Title:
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
        elsewhere=tuple(_folder(o["root"], o["rel"]) for o in others),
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
    held = [] if path is None else _by_path(conn, kind, posixpath.normpath(path))

    def first_with(column: str, value: int) -> sqlite3.Row | None:
        rows = _rows(conn, kind, f"t.{column} = ?", (value,))
        return rows[0] if rows else None

    row = _pick(kind, held, tmdb_id, tvdb_id, first_with)
    return None if row is None else _title(kind, row, _elsewhere(conn, kind, row["id"]))


def titles_for(
    conn: sqlite3.Connection, asks: Sequence[tuple[Kind, int | None, int | None, str | None]]
) -> tuple[Title | None, ...]:
    """``title_for`` of each (kind, tmdb_id, tvdb_id, path) of *asks*, in their order, reading
    each table once."""
    roots = _roots(conn)
    indexes = {kind: _index(conn, kind) for kind in {ask[0] for ask in asks}}
    elsewhere: dict[Kind, dict[int, list[sqlite3.Row]]] = {}
    for kind, (by_folder, by_id) in indexes.items():
        elsewhere[kind] = defaultdict(list)
        rows = {row["id"]: row for (column, _), row in by_id.items() if column == "tmdb_id"}
        for other in _elsewhere(conn, kind):
            elsewhere[kind][other["title_id"]].append(other)
            if other["rel"] is not None and other["title_id"] in rows:
                by_folder[other["root_folder_id"], other["rel"]].append(rows[other["title_id"]])
    found: list[Title | None] = []
    for kind, tmdb_id, tvdb_id, path in asks:
        by_folder, by_id = indexes[kind]
        held: list[sqlite3.Row] = []
        if path is not None:
            for root_id, relatives in _under(roots, posixpath.normpath(path)):
                for relative in relatives:
                    held += by_folder.get((root_id, relative), ())
        first_with = lambda column, value, ids=by_id: ids.get((column, value))  # noqa: E731
        row = _pick(kind, _deepest_first(held), tmdb_id, tvdb_id, first_with)
        found.append(None if row is None else _title(kind, row, elsewhere[kind][row["id"]]))
    return tuple(found)


def _index(
    conn: sqlite3.Connection, kind: Kind
) -> tuple[dict[tuple[int, str], list[sqlite3.Row]], dict[tuple[str, int], sqlite3.Row]]:
    """Every title of *kind*, by its folder and the first by each id."""
    by_folder: dict[tuple[int, str], list[sqlite3.Row]] = defaultdict(list)
    by_id: dict[tuple[str, int], sqlite3.Row] = {}
    # In id order, as the indexes ``title_for`` searches give them.
    for row in _rows(conn, kind, "1 ORDER BY t.id", ()):
        if row["root"] is not None and row["rel"] is not None:
            by_folder[row["root_folder_id"], row["rel"]].append(row)
        for column in ("tmdb_id", "tvdb_id") if kind == "tv" else ("tmdb_id",):
            by_id.setdefault((column, row[column]), row)
    return by_folder, by_id


def _pick(
    kind: Kind,
    held: Sequence[sqlite3.Row],
    tmdb_id: int | None,
    tvdb_id: int | None,
    first_with: Callable[[str, int], sqlite3.Row | None],
) -> sqlite3.Row | None:
    """Which title a library item is: of those *held* by its folder, deepest first, the first
    with an id given, else the deepest; with none, the one with the TMDB id, else the show
    with the TVDB id."""
    if held:
        named = [
            row
            for row in held
            if row["tmdb_id"] == tmdb_id
            or (kind == "tv" and tvdb_id is not None and row["tvdb_id"] == tvdb_id)
        ]
        return (named or held)[0]
    if tmdb_id is not None and (row := first_with("tmdb_id", tmdb_id)) is not None:
        return row
    return first_with("tvdb_id", tvdb_id) if kind == "tv" and tvdb_id is not None else None


def _roots(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, path FROM engine_root_folders").fetchall()


def _under(roots: Sequence[sqlite3.Row], path: str) -> Iterator[tuple[int, list[str]]]:
    """Each root folder *path* lies in, with the folders from it down to *path*."""
    for root in roots:
        prefix = root["path"].rstrip("/") + "/"
        if path.startswith(prefix):
            parts = path[len(prefix) :].split("/")
            yield root["id"], ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]


def _deepest_first(held: list[sqlite3.Row]) -> list[sqlite3.Row]:
    return sorted(held, key=lambda row: len(row["rel"] or ""), reverse=True)


def _by_path(conn: sqlite3.Connection, kind: Kind, path: str) -> list[sqlite3.Row]:
    """The titles whose folder holds *path*, deepest first."""
    held: list[sqlite3.Row] = []
    for root_id, relatives in _under(_roots(conn), path):
        marks = ", ".join("?" for _ in relatives)
        held += _rows(
            conn, kind, f"t.root_folder_id = ? AND t.path IN ({marks})", (root_id, *relatives)
        )
        held += _rows(
            conn,
            kind,
            f"t.id IN (SELECT t.id FROM {_away_from_home(kind)}"
            " WHERE COALESCE(f.root_folder_id, t.root_folder_id) = ?"
            f" AND COALESCE(f.folder, t.path) IN ({marks}))",
            (root_id, *relatives),
        )
    return _deepest_first(held)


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
    # Once, however many titles: it reads the disks.
    away = presence.files_away(conn) if any(ids.values()) else set()
    seasons_away = _seasons_away(conn, away)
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
                    own = [
                        (replace(s, away=seasons_away[title_id, s.number]), wanted)
                        for s, wanted in seasons[title_id]
                    ]
                    shown = _show_state(key, bool(row["monitored"]), own, grabs[title_id])
                else:
                    shown = _movie_state(key, row, grabs[title_id])
                    shown = replace(shown, away=("movie", title_id) in away)
                found[key] = replace(shown, year=row["year"])
    return found


def _seasons_away(
    conn: sqlite3.Connection, away: Collection[tuple[str, int]]
) -> Counter[tuple[int, int]]:
    """By series id and season, the episodes among those *away*."""
    found: Counter[tuple[int, int]] = Counter()
    for chunk in chunks([slot for kind, slot in away if kind == "episode"]):
        marks = ", ".join("?" for _ in chunk)
        found.update(
            (row["series_id"], row["season_number"])
            for row in conn.execute(
                f"SELECT series_id, season_number FROM engine_episodes WHERE id IN ({marks})",
                tuple(chunk),
            )
        )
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
            f"MIN(CASE WHEN NOT {_AIRED} THEN substr(e.air_date_utc, 1, 10) END) AS next_airing "
            "FROM engine_seasons s JOIN engine_series t ON t.id = s.series_id "
            "LEFT JOIN engine_episodes e "
            "ON e.series_id = s.series_id AND e.season_number = s.season_number "
            f"AND {COUNTED} "
            f"WHERE s.series_id IN ({marks}) GROUP BY s.series_id, s.season_number "
            "ORDER BY s.series_id, s.season_number",
            (*[now] * 6, *chunk),
        ).fetchall()
        unlisted = {
            (r["series_id"], r["season_number"]): r
            for r in conn.execute(
                "SELECT e.series_id, e.season_number, COUNT(*) AS episodes, SUM(t.monitored"
                " AND s.monitored AND s.evicted_at IS NULL AND e.monitored"
                f" AND e.air_date_utc IS NOT NULL AND {LOOKED_FOR}) AS sought"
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
        s if monitored else replace(s, wanted=False, active=False, missing=0, stopped=0)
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
    return TitleState(
        key,
        status,
        any(s.evicted for s in shown),
        _progress(grabs),
        shown,
        away=any(s.away for s in shown),
    )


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
        f"AND {_NOT_SHADOWED} AND (e.file_id IS NOT NULL OR {LOOKED_FOR}) "
        "AND e.air_date_utc >= ? AND e.air_date_utc < ?",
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
            f"p.root, t.path AS rel FROM engine_grabs g JOIN {_TABLE[kind]} t "
            "ON t.id = g.title_id JOIN engine_grab_places p ON p.grab_id = g.id "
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
    away = presence.files_away(conn)
    return tuple(sorted(files_by_id(conn, key, season, away).values(), key=lambda m: m.path))


def files_by_id(
    conn: sqlite3.Connection,
    key: TitleKey,
    season: int | None = None,
    away: Collection[tuple[str, int]] = (),
) -> dict[int, MediaFile]:
    """The files ``files_of`` gives, by their row's id. Those of the films and episodes *away*,
    as ``presence.files_away`` gives them, are marked so; no disk is read here."""
    title_id = _title_id(conn, key)
    paths = {
        r["file_id"]: r["path"]
        for r in conn.execute(
            "SELECT file_id, path FROM engine_file_places WHERE kind = ? AND title_id = ?",
            ("movie" if key.kind == "movie" else "episode", title_id),
        )
    }

    def made(row: sqlite3.Row, episodes: tuple[EpisodeRef, ...], is_away: bool) -> MediaFile:
        return _file(paths.get(row["id"]) or row["relative_path"], row, episodes, is_away)

    if key.kind == "movie":
        if season is not None:
            raise ValueError("a movie has no seasons")
        found = conn.execute(
            f"SELECT f.*, {_FETCHED} FROM engine_movies m"
            f" JOIN engine_movie_files f ON f.id = m.file_id{_FETCHED_FROM} WHERE m.id = ?",
            (title_id,),
        ).fetchall()
        return {f["id"]: made(f, (), ("movie", title_id) in away) for f in found}
    if (
        season is not None
        and conn.execute(
            "SELECT 1 FROM engine_seasons WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        ).fetchone()
        is None
    ):
        raise ValueError(f"no season {season} of {key}")
    rows = conn.execute(
        f"SELECT f.*, e.id AS slot, e.season_number, e.episode_number, {_FETCHED}"
        " FROM engine_episodes e"
        f" JOIN engine_episode_files f ON f.id = e.file_id{_FETCHED_FROM} WHERE e.series_id = ?"
        + ("" if season is None else " AND e.season_number = ?"),
        (title_id,) if season is None else (title_id, season),
    ).fetchall()
    episodes: dict[int, list[EpisodeRef]] = defaultdict(list)
    files: dict[int, sqlite3.Row] = {}
    for r in rows:
        files[r["id"]] = r
        episodes[r["id"]].append(EpisodeRef(r["season_number"], r["episode_number"]))
    return {
        i: made(f, tuple(sorted(episodes[i])), ("episode", f["slot"]) in away)
        for i, f in files.items()
    }


def _file(path: str, row: sqlite3.Row, episodes: tuple[EpisodeRef, ...], away: bool) -> MediaFile:
    return MediaFile(
        path=path,
        size_bytes=row["size_bytes"],
        quality=row["quality_name"] or "",
        imported_at=_when(row["added_at"]),
        episodes=episodes,
        release_name=row["release_title"] or "",
        grabbed=bool(row["grabbed"]),
        indexer=row["indexer"] or "",
        away=away,
    )


def imported_at(conn: sqlite3.Connection) -> dict[str, datetime]:
    """When each file the engine tracks was imported, by path; a file whose title has no
    folder yet is left out."""
    found: dict[str, datetime] = {}
    places: tuple[tuple[Kind, str], ...] = (("tv", "episode"), ("movie", "movie"))
    for kind, place in places:
        cursor = conn.execute(
            f"SELECT p.path, f.added_at FROM {_FILES[kind]} f JOIN engine_file_places p"
            " ON p.kind = ? AND p.file_id = f.id WHERE p.path IS NOT NULL",
            (place,),
        )
        for r in cursor:
            found[r["path"]] = _when(r["added_at"])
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
        " s.evicted_at IS NOT NULL AS evicted, f.quality_name"
        " FROM engine_episodes e JOIN engine_series t ON t.id = e.series_id"
        " JOIN engine_seasons s ON s.series_id = e.series_id"
        " AND s.season_number = e.season_number"
        " LEFT JOIN engine_episode_files f ON f.id = e.file_id"
        f" WHERE e.series_id = ? AND {_NOT_SHADOWED} AND {COUNTED}"
        + ("" if season is None else " AND e.season_number = ?")
        + " ORDER BY e.season_number, e.episode_number",
        (series_id, sql_time(now), *(() if season is None else (season,))),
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
        )
        for r in rows
    )


def ids_of(conn: sqlite3.Connection, key: TitleKey) -> TitleIds:
    """The title's own row id, its episodes' and its files', as ``TitleIds`` says.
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
