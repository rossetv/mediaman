"""Copy Sonarr's series and Radarr's movies, with their numbering and files, into the engine.

Each title goes in whole or not at all: a series with half its files would look like it
lacks the rest and fetch them again. A title the id map already holds is left alone, so
running this twice adds nothing, unless asked to refresh it: then its monitored flags,
episodes and files are read again and made what the arr holds now, the title whole or not
at all, keeping the engine rows of what is still there. A title the arr holds under a new
id, removed and added again, is the engine title of the same TMDB id (or TVDB id, of a
series) the map names by an id the arr no longer lists: the map moves to the new id. So is
one the engine holds with no map row for that arr, added by the engine itself or adopted
from Plex. Such a title may lack files the arr has, as one asked for before the move does: each
movie or episode with no file takes the arr's, where that is on disk, and a download under way
for it is stopped; what it wants stays. A series keeps Sonarr's numbering as it is (frozen), scene numbers and specials
included.
"""

from __future__ import annotations

import json
import logging
import posixpath
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from functools import partial
from typing import Any, Protocol

from mediaman.domain.engine.adopt_plex import (
    TRIES,
    Stopped,
    air_day,
    being_imported,
    episodes_lacking_files,
    match_episode,
    movie_lacks_file,
    record_file,
    stop_downloads,
    worse_than_stopped,
)
from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.engine.metadata.tmdb import (
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbRateLimitedError,
    TmdbResponseError,
)
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.language import UNKNOWN as UNKNOWN_LANGUAGE
from mediaman.domain.engine.release.language import parse_languages
from mediaman.domain.engine.release.quality_parse import parse_quality
from mediaman.platform.db import write_transaction
from mediaman.shared.arr_move import note_missing_files
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)


class Report(Protocol):
    def adopted(self, kind: str, count: int = 1) -> None: ...
    def skipped(self, kind: str, count: int = 1) -> None: ...
    def unresolved(self, kind: str, line: str, *, left_out: bool = False) -> None: ...


class _Unresolved(Exception):
    """A title that cannot be adopted as the arr holds it; the text says why."""


class _Late(Exception):
    """A download of a title started since those under way were stopped."""


class _LeftOut(_Unresolved):
    """A title that can never be adopted as the arr holds it, and that nothing done here
    would change: no TMDB id to be found, or a movie whose TMDB id is already the engine title
    of another record the arr lists."""


_QUALITIES: dict[str, q.Quality] = {
    v.name.casefold(): v for v in vars(q).values() if isinstance(v, q.Quality)
}
# Sonarr names its remuxes after the source; Radarr, and the engine, after the remux.
_QUALITIES["bluray-1080p remux"] = q.REMUX_1080P
_QUALITIES["bluray-2160p remux"] = q.REMUX_2160P

# Titles whose arr data is read together, before any of them is written.
TITLES_PER_GROUP = 25

_NO_TMDB_SERIES = "TMDB has no series for TVDB id {}"

_HDR_TYPES = frozenset({"hdr", "hdr10", "hdr10plus", "hlg", "pq"})


def adopt_titles(
    conn: sqlite3.Connection,
    data: Mapping[str, Any],
    report: Report,
    now: str,
    *,
    tmdb_ids: Mapping[int, int | str] | None = None,
    profiles: Mapping[str, Mapping[Any, int]] | None = None,
    checkpoint: Callable[[], None] | None = None,
    idle: Callable[[], AbstractContextManager[None]] = nullcontext,
    refresh: bool = False,
    disk: FilesOnDisk | None = None,
) -> None:
    """Adopt every Sonarr series and Radarr movie in *data* (raw v3 JSON) into the engine.

    *data*'s ``sonarr_episodes`` and ``sonarr_episodefiles`` need only answer ``get(series_id)``;
    they are asked, for the next ``TITLES_PER_GROUP`` titles still to adopt, inside ``with
    idle():``, which is where a caller releases its write so an arr read never holds it, and
    each group is dropped once adopted. *tmdb_ids* is what ``find_tmdb_ids`` found for the series Sonarr holds no
    TMDB id for; without it such a series is reported and left out. *profiles* is each app's
    arr profile id -> engine profile id, as ``config.adopt_config`` returns it: a title whose
    arr profile is not its library's keeps its own. Joins the caller's transaction, never
    commits; *checkpoint* is called before each title, where the caller may commit; *idle*
    returns a context manager that is entered around each group's arr reads. With
    *refresh*, a title already adopted is refreshed rather than skipped. The files under the
    root folders *disk* names are looked for on disk there too, and one that is not where its
    app says is left out; files elsewhere are taken on the app's word.
    """
    disk = disk or FilesOnDisk()
    profiles = profiles or {}
    # Rows left by an earlier run whose engine rows are gone would point at reused ids.
    with write_transaction(conn):
        id_map.drop_orphans(conn)
    episodes = data.get("sonarr_episodes") or {}
    files = data.get("sonarr_episodefiles") or {}
    series_list = data.get("sonarr_series") or []
    listed = {s.get("id") for s in series_list}
    for group in _groups(series_list):
        # Read from the arr with the caller's write released, so a slow app cannot hold it.
        with idle():
            lacking = (
                set() if refresh else _lacking_files(conn, "sonarr", "series", group, listed, now)
            )
            loaded = {
                s["id"]: (episodes.get(s["id"]) or [], files.get(s["id"]) or [])
                for s in group
                if s.get("id") in lacking or _to_read(conn, "sonarr", "series", s, refresh)
            }
            looked = disk.look(
                conn, "series", [(s, loaded[s["id"]][1]) for s in group if s.get("id") in loaded]
            )
        waiting: list[_Fill] = []
        for series in group:
            if checkpoint is not None:
                checkpoint()
            read = series.get("id") in loaded
            arr = (*loaded.pop(series.get("id"), ([], [])), looked)
            _adopt_one(
                conn,
                report,
                "sonarr",
                "series",
                series,
                listed,
                partial(
                    _adopt_series, conn, series, *arr, now, tmdb_ids, profiles.get("sonarr") or {}
                ),
                partial(_refresh_series, conn, series, *arr, now) if refresh else None,
                _Fill(
                    partial(_fill_series, conn, series, *arr, now),
                    partial(_stop_episodes, conn, series, *arr, now),
                    waiting,
                )
                if read and not refresh
                else None,
            )
        _fill_waiting(conn, report, waiting, idle)
    # Movie files come as a list, or as an object read page by page that answers ``get``.
    movie_files: Any = data.get("radarr_moviefiles") or {}
    if isinstance(movie_files, list):
        movie_files = {f["movieId"]: f for f in movie_files if _positive(f.get("movieId"))}
    movies = data.get("radarr_movies") or []
    listed = {m.get("id") for m in movies}
    for group in _groups(movies):
        with idle():
            lacking = (
                set() if refresh else _lacking_files(conn, "radarr", "movie", group, listed, now)
            )
            found = {
                m["id"]: movie_files.get(m["id"]) or m.get("movieFile")
                for m in group
                if m.get("id") in lacking or _to_read(conn, "radarr", "movie", m, refresh)
            }
            looked = disk.look(
                conn,
                "movie",
                [(m, [f]) for m in group if (f := found.get(m.get("id"))) is not None],
            )
        waiting = []
        for movie in group:
            if checkpoint is not None:
                checkpoint()
            read = movie.get("id") in found
            movie_file = found.pop(movie.get("id"), None)
            missing = None if movie_file is None else looked.get(id(movie_file))
            _adopt_one(
                conn,
                report,
                "radarr",
                "movie",
                movie,
                listed,
                partial(
                    _adopt_movie,
                    conn,
                    movie,
                    movie_file,
                    missing,
                    now,
                    profiles.get("radarr") or {},
                ),
                partial(_refresh_movie, conn, movie, movie_file, missing, now) if refresh else None,
                _Fill(
                    partial(_fill_movie, conn, movie, movie_file, missing, now),
                    partial(_stop_movie, conn, movie_file, missing, now),
                    waiting,
                )
                if read and not refresh
                else None,
            )
        _fill_waiting(conn, report, waiting, idle)


class FilesOnDisk:
    """The files the apps list, looked for on disk: *roots* are the root folders this process
    sees, and *found* and *lost* count, by root folder, those there and not, *first_lost* with
    why the first is not. *check* is called between titles, and may raise to stop."""

    def __init__(
        self, roots: Collection[str] = (), check: Callable[[], None] = lambda: None
    ) -> None:
        self.roots, self._check = roots, check
        self.found: Counter[str] = Counter()
        self.lost: Counter[str] = Counter()
        self.first_lost: dict[str, str] = {}

    def look(
        self,
        conn: sqlite3.Connection,
        kind: str,
        titles: Iterable[tuple[Mapping[str, Any], list[Any]]],
    ) -> _Looked:
        """Which of the titles' files must not be taken for them, and why: every file the move
        records has passed here. Raises DiskSilent for a disk that does not answer."""
        roots = {
            row["id"]: row["path"]
            for row in conn.execute("SELECT id, path FROM engine_root_folders")
            if row["path"] in self.roots
        }
        looked: _Looked = {}
        for title, files in titles:
            try:
                root_id, folder = _location(conn, kind, title)
            except _Unresolved:
                continue
            if (root := roots.get(root_id)) is None:
                continue
            self._check()
            sizes: dict[str, int] = {}
            files_at: dict[str, list[Any]] = {}
            for f in files:
                if (name := _text(f.get("relativePath"))) is None:
                    continue
                if not _can_be_stored(name):
                    looked[id(f)] = "has a name mediaman cannot use, such as one with a backslash"
                    continue
                path = posixpath.join(root, folder, name)
                sizes[path] = _positive(f.get("size")) or 0
                files_at.setdefault(path, []).append(f)
            wrong = on_disk.unusable(root, sizes)
            self.lost[root] += len(wrong)
            self.found[root] += len(sizes) - len(wrong)
            if wrong:
                self.first_lost.setdefault(root, next(iter(wrong.values())))
            looked.update((id(f), wrong.get(path, "")) for path in sizes for f in files_at[path])
        return looked


def _can_be_stored(path: str) -> bool:
    try:
        store.clean_relative_path(path)
    except ValueError:
        return False
    return True


# Of each arr file looked for, by its record's identity: why it is not the one the app lists,
# empty when it is. A file not looked for is not in it.
_Looked = dict[int, str]


@dataclass
class _Fill:
    """How a title the engine has takes the arr's files: at once, or once its downloads are
    stopped, which only a caller with no write open can do."""

    fill: Callable[..., None]
    stop: Callable[..., Stopped]
    waiting: list[_Fill]
    engine_id: int = 0
    kind: str = ""
    name: str = ""


def _fill_waiting(
    conn: sqlite3.Connection,
    report: Report,
    waiting: list[_Fill],
    idle: Callable[[], AbstractContextManager[None]],
) -> None:
    """Stop the downloads of titles whose files are here after all, then give them those."""
    if not waiting:
        return
    left: list[tuple[_Fill, Stopped]] = [(each, {}) for each in waiting]
    for _ in range(TRIES):
        with idle():
            for each, stopped in left:
                stopped |= each.stop(engine_id=each.engine_id)
        late = []
        for each, stopped in left:
            write = partial(each.fill, engine_id=each.engine_id)
            if not _whole(conn, report, each.kind, each.name, write):
                late.append((each, stopped))
            elif worse := worse_than_stopped(conn, stopped):
                report.unresolved("worse copies", f"{each.name}: {worse}")
        left = late
        if not left:
            return
    for each, _stopped in left:
        why = "a download of it kept starting, so its files were left; bring the apps over again"
        report.unresolved(each.kind, f"{each.name}: {why}")


def _downloading(conn: sqlite3.Connection, kind: str, engine_id: int) -> bool:
    if kind == "movie":
        return movie_lacks_file(conn, engine_id, idle=False) and not movie_lacks_file(
            conn, engine_id
        )
    return episodes_lacking_files(conn, engine_id, idle=False) != episodes_lacking_files(
        conn, engine_id
    )


def _groups(titles: list[Any]) -> Iterator[list[Any]]:
    for start in range(0, len(titles), TITLES_PER_GROUP):
        yield titles[start : start + TITLES_PER_GROUP]


def _to_read(
    conn: sqlite3.Connection, service: str, kind: str, record: Mapping[str, Any], refresh: bool
) -> bool:
    """Whether ``_adopt_one`` will adopt or refresh the title, so its arr data is worth reading."""
    arr_id = _positive(record.get("id"))
    if arr_id is None:
        return False
    engine_id = id_map.engine_id(conn, service, kind, arr_id)
    return refresh or not _still_adopted(conn, kind, engine_id, record)


def _adopt_one(
    conn: sqlite3.Connection,
    report: Report,
    service: str,
    kind: str,
    record: Mapping[str, Any],
    listed: set[Any],
    adopt: Callable[[Report], None],
    refresh: Callable[..., None] | None = None,
    fill: _Fill | None = None,
) -> None:
    arr_id = _positive(record.get("id"))
    name = _name(record)
    if arr_id is None:
        report.unresolved(kind, f"{name}: the other app’s record has no id", left_out=True)
        return
    engine_id = id_map.engine_id(conn, service, kind, arr_id)
    if engine_id is None or not _still_adopted(conn, kind, engine_id, record):
        readded = _readded(conn, service, kind, record, listed)
        if readded is not None:
            id_map.record(conn, service, kind, arr_id, readded)
            report.adopted(f"{kind} matched to its old id")
            engine_id = readded
    if engine_id is not None and _still_adopted(conn, kind, engine_id, record):
        report.skipped(kind)
        if _link_to_library(conn, kind, engine_id):
            report.adopted("library links")
        if refresh is not None:
            _whole(conn, report, f"{kind} refreshed", name, partial(refresh, engine_id=engine_id))
        elif fill is not None:
            if _downloading(conn, kind, engine_id):
                fill.engine_id, fill.kind, fill.name = engine_id, f"{kind} files", name
                fill.waiting.append(fill)
            else:
                write = partial(fill.fill, engine_id=engine_id)
                _whole(conn, report, f"{kind} files", name, write)
        return
    _whole(conn, report, kind, name, adopt)


def _whole(
    conn: sqlite3.Connection, report: Report, kind: str, name: str, write: Callable[..., None]
) -> bool:
    """Run *write* for one title, keeping all it writes and reports or none of it. False where
    a download started since they were stopped, so nothing is kept and it is to be run again."""
    held = _Held()
    try:
        with _atomic(conn):
            write(held)
    except _Late:
        return False
    except _Unresolved as exc:
        report.unresolved(kind, f"{name}: {exc}", left_out=isinstance(exc, _LeftOut))
    except (ValueError, LookupError, sqlite3.IntegrityError) as exc:
        logger.warning("adopt_titles.not_saved title=%r error=%s", name, exc)
        report.unresolved(kind, f"{name}: mediaman could not save it")
    else:
        held.pass_on(report)
    return True


def _still_adopted(
    conn: sqlite3.Connection, kind: str, engine_id: int | None, record: Mapping[str, Any]
) -> bool:
    """Whether the mapped engine row is still there and still this title: a map row can
    outlive the engine tables, and their ids then start again."""
    if engine_id is None:
        return False
    table = "engine_series" if kind == "series" else "engine_movies"
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (engine_id,)).fetchone()
    if row is None:
        return False
    if row["tmdb_id"] == _positive(record.get("tmdbId")):
        return True
    return (
        kind == "series" and row["tvdb_id"] is not None and row["tvdb_id"] == record.get("tvdbId")
    )


def _readded(
    conn: sqlite3.Connection,
    service: str,
    kind: str,
    record: Mapping[str, Any],
    listed: set[Any],
) -> int | None:
    """The engine title the arr record is, when the map names it by no id the arr lists: the
    one of the same TMDB id, or TVDB id of a series, the map names by an id the arr no longer
    lists (removed and added again), or that has no map row for the arr at all (added by the
    engine itself, or adopted from Plex). Of the second, a series matches by TMDB id only
    when its TVDB id is not another one, and by TVDB id only when the record has no TMDB id:
    a series sharing one id and not the other is another title.
    None when no title, or more than one, matches."""
    tmdb_id = _positive(record.get("tmdbId"))
    tvdb_id = _positive(record.get("tvdbId")) if kind == "series" else None
    if kind == "series":
        sql = "SELECT t.id, t.tmdb_id, t.tvdb_id, m.arr_id FROM engine_series t"
        match = "t.tmdb_id = ? OR t.tvdb_id = ?"
        args: tuple[Any, ...] = (tmdb_id, tvdb_id)
    else:
        sql, match, args = (
            "SELECT t.id, t.tmdb_id, NULL, m.arr_id FROM engine_movies t",
            "t.tmdb_id = ?",
            (tmdb_id,),
        )
    rows = conn.execute(
        f"{sql} LEFT JOIN arr_id_map m ON m.engine_id = t.id AND m.service = ? AND m.arr_kind = ?"
        f" WHERE {match}",
        (service, kind, *args),
    ).fetchall()
    found = set()
    for title, title_tmdb, title_tvdb, mapped in rows:
        if mapped is not None:
            if mapped not in listed:
                found.add(title)
        elif (title_tmdb == tmdb_id and (tvdb_id is None or title_tvdb in (None, tvdb_id))) or (
            tmdb_id is None and tvdb_id is not None and title_tvdb == tvdb_id
        ):
            found.add(title)
    return found.pop() if len(found) == 1 else None


def _lacking_files(
    conn: sqlite3.Connection,
    service: str,
    kind: str,
    group: list[Any],
    listed: set[Any],
    now: str,
) -> set[int]:
    """The arr ids of *group*'s titles the engine already has but may lack files of: one met for
    the first time with any file missing, and one adopted before that still wants something,
    which the arr may have fetched since, or had files left out, which may be back."""
    lacking: set[int] = set()
    for record in group:
        arr_id = _positive(record.get("id"))
        if arr_id is None:
            continue
        known = id_map.engine_id(conn, service, kind, arr_id)
        if known is None or not _still_adopted(conn, kind, known, record):
            known, first = _readded(conn, service, kind, record, listed), True
        else:
            first = False
        if known is None:
            continue
        if kind == "movie":
            lacks = movie_lacks_file(conn, known, idle=False)
        else:
            gaps = episodes_lacking_files(conn, known, idle=False)
            lacks = bool(gaps) and (
                first
                or bool(gaps & _wanted_episodes(conn, known, now))
                or bool(gaps & _left_out(conn, known).keys())
            )
        if lacks:
            lacking.add(arr_id)
    return lacking


def _wanted_episodes(conn: sqlite3.Connection, series_id: int, now: str) -> set[int]:
    rows = conn.execute(
        "SELECT e.id FROM engine_episodes e JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE e.series_id = ? AND e.monitored AND n.monitored AND s.monitored"
        " AND e.air_date_utc <= ?",
        (series_id, now),
    )
    return {row[0] for row in rows}


# Of each series, by its id, the episodes whose files were left out as not usable, each with
# whether the move stopped wanting it for that: ``{episode id: was wanted}`` as JSON.
_LEFT_OUT_KEY = "move_left_out:"


def _left_out(conn: sqlite3.Connection, series_id: int) -> dict[int, bool]:
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (f"{_LEFT_OUT_KEY}{series_id}",)
    ).fetchone()
    return {} if row is None else {int(e): was for e, was in json.loads(row[0]).items()}


def _keep_left_out(conn: sqlite3.Connection, series_id: int, episodes: dict[int, bool]) -> None:
    key = f"{_LEFT_OUT_KEY}{series_id}"
    if episodes:
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
            (key, json.dumps(episodes)),
        )
    else:
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (key,))


def want_left_out(conn: sqlite3.Connection) -> None:
    """Want again the episodes the move stopped wanting because their files were not there, as a
    person has given it up: no other run is to bring them. Joins the caller's transaction."""
    note_missing_files(conn, {"sonarr": 0, "radarr": 0})
    for (key,) in conn.execute(
        "SELECT key FROM engine_meta WHERE substr(key, 1, ?) = ?",
        (len(_LEFT_OUT_KEY), _LEFT_OUT_KEY),
    ).fetchall():
        series_id = int(key.removeprefix(_LEFT_OUT_KEY))
        lacking = {
            row[0]
            for row in conn.execute(
                "SELECT id FROM engine_episodes WHERE series_id = ? AND file_id IS NULL",
                (series_id,),
            )
        }
        noted = {e: was for e, was in _left_out(conn, series_id).items() if e in lacking}
        store.set_episodes_monitored(conn, [e for e, was in noted.items() if was], True)
        _keep_left_out(conn, series_id, dict.fromkeys(noted, False))


# Why a file is left for another run: nothing shows it is whole, and the download under way
# would replace a file recorded now.
_PUT_OFF = "left for another run: {} gives no size, and a download is under way"


def _stop_movie(
    conn: sqlite3.Connection,
    movie_file: Mapping[str, Any] | None,
    missing: str | None,
    now: str,
    *,
    engine_id: int,
) -> Stopped:
    sure = missing == "" and movie_file is not None and _positive(movie_file.get("size"))
    return stop_downloads(conn, now, movie_id=engine_id) if sure else {}


def _stop_episodes(
    conn: sqlite3.Connection,
    series: Mapping[str, Any],
    episodes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    looked: _Looked,
    now: str,
    *,
    engine_id: int,
) -> Stopped:
    fits, _, _, _ = _episodes_to_fill(conn, engine_id, series, episodes, files, looked)
    sure = [e for f, held, _ in fits if _positive(f.get("size")) for e in held]
    return stop_downloads(conn, now, episode_ids=sure)


def _fill_movie(
    conn: sqlite3.Connection,
    movie: Mapping[str, Any],
    movie_file: Mapping[str, Any] | None,
    missing: str | None,
    now: str,
    report: Report,
    *,
    engine_id: int,
) -> None:
    """Give a movie the engine has with no file the one Radarr has, in Radarr's folder. It is
    improved from then on only where Radarr would."""
    if movie_file is None or not movie_lacks_file(conn, engine_id, idle=False):
        return
    if missing != "":
        raise _Unresolved(f"its file {missing or 'was not looked for on disk'}")
    importing = being_imported(conn, "movie", engine_id)
    if not movie_lacks_file(conn, engine_id) or importing:
        if not _positive(movie_file.get("size")):
            why = _PUT_OFF.format("the films app")
            report.unresolved("films put off", f"{_name(movie)}: its file was {why}")
        elif not importing:
            raise _Late
        return
    _relocate(conn, "movie", movie, engine_id)
    if not movie.get("monitored"):
        conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (engine_id,))
    engine_file = store.add_movie_file(
        conn,
        engine_id,
        _text(movie_file.get("relativePath")) or "",
        _time(movie_file.get("dateAdded")) or now,
        **_file_fields(report, movie_file, "movie"),
    )
    if (arr_id := _positive(movie_file.get("id"))) is not None:
        id_map.record(conn, "radarr", "moviefile", arr_id, engine_file)
    report.adopted("moviefile")


def _episodes_to_fill(
    conn: sqlite3.Connection,
    engine_id: int,
    series: Mapping[str, Any],
    episodes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    looked: _Looked,
    *,
    idle: bool = False,
) -> tuple[list[tuple[dict[str, Any], list[int], list[int]]], dict[int, str], set[int], bool]:
    """Each file Sonarr has on disk for episodes the engine has with no file, with those, and
    which of them Sonarr does not want; each such episode whose file cannot be used, with why;
    and those being downloaded whose file Sonarr gives no size of. Last, whether *idle* left
    out an episode whose file has a size, so that its download is one to stop.

    An episode is told by the id map, else by its number where the air dates agree, as the
    engine may number the series otherwise. A series with files keeps its folder, so only what
    is in that one fits. *idle* leaves out episodes with a download under way."""
    try:
        root_id, folder = _location(conn, "series", series)
    except _Unresolved:
        return [], {}, set(), False
    row = conn.execute("SELECT * FROM engine_series WHERE id = ?", (engine_id,)).fetchone()
    rows = store.list_episodes(conn, engine_id)
    if any(e["file_id"] is not None for e in rows) and (
        (row["root_folder_id"], row["path"]) != (root_id, store.clean_relative_path(folder))
    ):
        return [], {}, set(), False
    numbered = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
    dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
    lacking = episodes_lacking_files(conn, engine_id, idle=False)
    downloading = lacking - episodes_lacking_files(conn, engine_id)
    by_file: dict[int, list[int]] = {}
    unwanted: set[int] = set()
    for ep in episodes:
        season, file_id = _number(ep.get("seasonNumber")), _positive(ep.get("episodeFileId"))
        if season is None or file_id is None:
            continue
        arr_id = _positive(ep.get("id"))
        known = None if arr_id is None else _mapped_row(conn, "episode", arr_id, engine_id)
        if known is None:
            aired = air_day(_time(ep.get("airDateUtc")) or ep.get("airDate"))
            number = _number(ep.get("episodeNumber"))
            known, _ = match_episode(numbered, dated, season, number, aired)
        if known in lacking:
            lacking.discard(known)
            by_file.setdefault(file_id, []).append(known)
            if not ep.get("monitored"):
                unwanted.add(known)
    fits: list[tuple[dict[str, Any], list[int], list[int]]] = []
    lost: dict[int, str] = {}
    put_off: set[int] = set()
    late = False
    for f in files:
        held = by_file.get(f.get("id") or 0, [])
        if why := looked.get(id(f)):
            lost |= dict.fromkeys(held, why)
        elif why == "":
            if not _positive(f.get("size")):
                put_off.update(e for e in held if e in downloading)
            if idle:
                late = late or bool(_positive(f.get("size")) and downloading.intersection(held))
                held = [e for e in held if e not in downloading]
            if held:
                fits.append((f, held, [e for e in held if e in unwanted]))
    return fits, lost, put_off, late


def _fill_series(
    conn: sqlite3.Connection,
    series: Mapping[str, Any],
    episodes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    looked: _Looked,
    now: str,
    report: Report,
    *,
    engine_id: int,
) -> None:
    """Give the episodes of a series the engine has with no file the ones Sonarr has. They are
    improved from then on only where Sonarr would. One the move stopped wanting, as its file was
    not there before, is wanted again as it was."""
    fits, lost, put_off, late = _episodes_to_fill(
        conn, engine_id, series, episodes, files, looked, idle=True
    )
    if late and not being_imported(conn, "tv", engine_id):
        raise _Late
    noted = _left_out(conn, engine_id)
    if lost or put_off:
        noted = {**dict.fromkeys([*lost, *put_off], False), **noted}
        _keep_left_out(conn, engine_id, noted)
    if lost:
        report.unresolved("files left out", _left_out_line(series, list(lost.values())))
    if put_off:
        n, why = len(put_off), _PUT_OFF.format("the series app")
        what = "the file of 1 episode was" if n == 1 else f"the files of {n} episodes were"
        report.unresolved("series put off", f"{_name(series)}: {what} {why}")
    if not fits or being_imported(conn, "tv", engine_id):
        return
    _relocate(conn, "series", series, engine_id)
    for f, held, unwanted in fits:
        engine_file = record_file(
            conn,
            engine_id,
            held,
            _text(f.get("relativePath")) or "",
            _time(f.get("dateAdded")) or now,
            **_file_fields(report, f, "tv"),
        )
        id_map.record(conn, "sonarr", "episodefile", f["id"], engine_file)
        store.set_episodes_monitored(conn, unwanted, False)
        again = [e for e in held if noted.pop(e, False) and e not in unwanted]
        store.set_episodes_monitored(conn, again, True)
        report.adopted("episodefile")
    _keep_left_out(conn, engine_id, noted)


def _left_out_line(series: Mapping[str, Any], reasons: list[str]) -> str:
    n = len(reasons)
    were = "1 file was" if n == 1 else f"{n} files were"
    return f"{_name(series)}: {were} left out (the first {reasons[0]})"


def _link_to_library(conn: sqlite3.Connection, kind: str, engine_id: int) -> bool:
    """Give an adopted title with no Plex library the one now set to its root folder, when
    exactly one is, so the library's profile reaches it; joins the caller's transaction."""
    table = "engine_series" if kind == "series" else "engine_movies"
    updated = conn.execute(
        f"UPDATE {table} AS t SET plex_library_id = (SELECT plex_library_id"
        "  FROM engine_library_settings l WHERE l.root_folder_id = t.root_folder_id)"
        f" WHERE t.id = ? AND t.plex_library_id IS NULL AND (SELECT COUNT(*)"
        "  FROM engine_library_settings l WHERE l.root_folder_id = t.root_folder_id) = 1",
        (engine_id,),
    ).rowcount
    return updated > 0


class _Held:
    """What one title reports, passed on only once the title is kept."""

    def __init__(self) -> None:
        self._calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def adopted(self, kind: str, count: int = 1) -> None:
        self._calls.append(("adopted", (kind, count), {}))

    def skipped(self, kind: str, count: int = 1) -> None:
        self._calls.append(("skipped", (kind, count), {}))

    def unresolved(self, kind: str, line: str, *, left_out: bool = False) -> None:
        self._calls.append(("unresolved", (kind, line), {"left_out": left_out}))

    def pass_on(self, report: Report) -> None:
        for method, args, kwargs in self._calls:
            getattr(report, method)(*args, **kwargs)


@contextmanager
def _atomic(conn: sqlite3.Connection) -> Iterator[None]:
    """Everything in the block is kept, or none of it, inside the caller's transaction too."""
    with write_transaction(conn):
        conn.execute("SAVEPOINT adopt_title")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK TO adopt_title")
            conn.execute("RELEASE adopt_title")
            raise
        conn.execute("RELEASE adopt_title")


# --- Series --------------------------------------------------------------


def _adopt_series(
    conn: sqlite3.Connection,
    series: Mapping[str, Any],
    episodes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    looked: _Looked,
    now: str,
    tmdb_ids: Mapping[int, int | str] | None,
    profiles: Mapping[Any, int],
    report: Report,
) -> None:
    tmdb_id = _series_tmdb_id(series, tmdb_ids)
    root_id, relative = _location(conn, "series", series)
    taken = conn.execute("SELECT id FROM engine_series WHERE tmdb_id = ?", (tmdb_id,)).fetchone()
    if taken is not None:
        raise _Unresolved(
            f"TMDB id {tmdb_id} is already another series in the engine;"
            " its episodes and files were not copied"
        )
    monitor_new = "none" if series.get("monitorNewItems") == "none" else "all"
    series_id = store.add_series(
        conn,
        tmdb_id=tmdb_id,
        title=_text(series.get("title")) or f"TMDB {tmdb_id}",
        now=_time(series.get("added")) or now,
        series_type="anime" if series.get("seriesType") == "anime" else "standard",
        monitor_new=monitor_new,
        numbering_source="frozen",
        **_without_none(
            tvdb_id=_positive(series.get("tvdbId")),
            imdb_id=_text(series.get("imdbId")),
            tvmaze_id=_positive(series.get("tvMazeId")),
            sort_title=_text(series.get("sortTitle")),
            year=_positive(series.get("year")),
            original_language=_language_code(series.get("originalLanguage")),
            status=_text(series.get("status")),
            runtime_minutes=_positive(series.get("runtime")),
            monitored=int(bool(series.get("monitored"))),
            root_folder_id=root_id,
            path=relative,
        ),
        **_library_and_profile(conn, root_id, profiles.get(_arr_profile(series))),
    )
    id_map.record(conn, "sonarr", "series", series["id"], series_id)
    report.adopted("series")
    for alt in series.get("alternateTitles") or []:
        # A scene title is named with the scene season, as XEM's aliases are.
        season = _number(alt.get("sceneSeasonNumber"))
        _alias(
            conn,
            "series",
            series_id,
            alt.get("title"),
            season if season is not None else _number(alt.get("seasonNumber")),
        )

    for number, monitored in _seasons(series, episodes).items():
        store.add_season(conn, series_id, number, monitored)

    by_file: dict[int, list[int]] = {}
    for ep in episodes:
        engine_episode = _adopt_episode(conn, series_id, ep)
        if engine_episode is None:
            report.unresolved("episode", f"{_name(series)}: an episode has no season or number")
            continue
        report.adopted("episode")
        if (file_id := _positive(ep.get("episodeFileId"))) is not None:
            by_file.setdefault(file_id, []).append(engine_episode)

    listed: set[int] = set()
    left_out: list[str] = []
    not_wanted: dict[int, bool] = {}
    recorded = False
    for f in files:
        file_id = _positive(f.get("id"))
        if file_id is None:
            continue
        listed.add(file_id)
        held = by_file.get(file_id)
        if not held:
            report.unresolved(
                "episodefile", f"{_name(series)}: {f.get('relativePath')} has no episode"
            )
            continue
        if missing_file := looked.get(id(f)):
            # Not wanted while another run may bring it: it might fetch a second copy.
            left_out.append(missing_file)
            not_wanted.update(dict.fromkeys(held, False))
            continue
        recorded = True
        fields = _file_fields(report, f, "tv")
        engine_file = store.add_episode_file(
            conn,
            held,
            _text(f.get("relativePath")) or "",
            _time(f.get("dateAdded")) or now,
            **fields,
        )
        id_map.record(conn, "sonarr", "episodefile", file_id, engine_file)
        report.adopted("episodefile")
    if missing := sorted(by_file.keys() - listed):
        # Adopted without it, its episodes would be wanted and fetched again.
        raise _Unresolved(
            f"the series app did not list the episode files {missing} its episodes name"
        )
    if left_out:
        if not recorded:
            raise _Unresolved(
                f"none of its files is as the series app lists it; the first {left_out[0]}"
            )
        for e in store.list_episodes(conn, series_id):
            if e["id"] in not_wanted:
                not_wanted[e["id"]] = bool(e["monitored"])
        store.set_episodes_monitored(conn, not_wanted, False)
        _keep_left_out(conn, series_id, not_wanted)
        report.unresolved("files left out", _left_out_line(series, left_out))


def _seasons(series: Mapping[str, Any], episodes: list[dict[str, Any]]) -> dict[int, bool]:
    """Each season's number and whether it is wanted, as Sonarr holds them."""
    seasons = {
        n: bool(s.get("monitored"))
        for s in series.get("seasons") or []
        if (n := _number(s.get("seasonNumber"))) is not None
    }
    for ep in episodes:
        n = _number(ep.get("seasonNumber"))
        if n is not None and n not in seasons:
            # A season Sonarr does not list is wanted only as its episodes are; specials never.
            seasons[n] = n != 0 and bool(series.get("monitored"))
    return dict(sorted(seasons.items()))


def _refresh_series(
    conn: sqlite3.Connection,
    series: Mapping[str, Any],
    episodes: list[dict[str, Any]],
    files: list[dict[str, Any]],
    looked: _Looked,
    now: str,
    report: Report,
    *,
    engine_id: int,
) -> None:
    """Make the adopted series *engine_id* what Sonarr holds now: its monitored flags, its
    episodes and its files. An episode or file Sonarr still lists keeps its engine row; an
    episode it no longer lists is no longer wanted, and a file it no longer lists is dropped.
    Its folder follows Sonarr's, renamed or moved to another root folder. Its numbering is
    Sonarr's from now on (frozen), as an adopted series's is, even where the engine or Plex
    added it: another source would renumber the episodes away from their files. One with a file
    that is not on disk as Sonarr lists it is left as it was."""
    if missing_file := next((why for f in files if (why := looked.get(id(f)))), None):
        raise _Unresolved(f"a file of it {missing_file}")
    conn.execute(
        "UPDATE engine_series SET monitored = ?, numbering_source = 'frozen' WHERE id = ?",
        (int(bool(series.get("monitored"))), engine_id),
    )
    _relocate(conn, "series", series, engine_id)
    for number, monitored in _seasons(series, episodes).items():
        store.add_season(conn, engine_id, number, monitored)
        conn.execute(
            "UPDATE engine_seasons SET monitored = ? WHERE series_id = ? AND season_number = ?",
            (int(monitored), engine_id, number),
        )
    # Every episode is unlinked first and linked again to the file Sonarr names for it now.
    conn.execute(
        "UPDATE engine_episodes SET file_id = NULL, monitored = 0 WHERE series_id = ?",
        (engine_id,),
    )
    by_file: dict[int, list[int]] = {}
    for ep, row in zip(episodes, _episode_rows(conn, engine_id, episodes), strict=True):
        engine_episode = _refresh_episode(conn, engine_id, ep, row, report)
        if engine_episode is None:
            report.unresolved("episode", f"{_name(series)}: an episode has no season or number")
            continue
        if (file_id := _positive(ep.get("episodeFileId"))) is not None:
            by_file.setdefault(file_id, []).append(engine_episode)

    listed = {file_id: f for f in files if (file_id := _positive(f.get("id"))) is not None}
    if missing := sorted(by_file.keys() - listed.keys()):
        raise _Unresolved(
            f"the series app did not list the episode files {missing} its episodes name"
        )
    kept: set[int] = set()
    for file_id, f in listed.items():
        held = by_file.get(file_id)
        if not held:
            report.unresolved(
                "episodefile", f"{_name(series)}: {f.get('relativePath')} has no episode"
            )
            continue
        engine_file = _mapped_row(conn, "episodefile", file_id, engine_id) or _file_at(
            conn, "engine_episode_files", "series_id", engine_id, f, kept
        )
        if engine_file is None:
            engine_file = store.add_episode_file(
                conn,
                held,
                _text(f.get("relativePath")) or "",
                _time(f.get("dateAdded")) or now,
                **_file_fields(report, f, "tv"),
            )
            id_map.record(conn, "sonarr", "episodefile", file_id, engine_file)
            report.adopted("episodefile")
        else:
            id_map.record(conn, "sonarr", "episodefile", file_id, engine_file)
            _rewrite_file(conn, "engine_episode_files", engine_file, f, now, report, "tv")
            conn.executemany(
                "UPDATE engine_episodes SET file_id = ? WHERE id = ?",
                [(engine_file, e) for e in held],
            )
        kept.add(engine_file)
    _drop_files(conn, "sonarr", "series_id", engine_id, kept, report)
    _keep_left_out(conn, engine_id, {})
    report.adopted("series refreshed")


def _episode_rows(
    conn: sqlite3.Connection, series_id: int, episodes: list[dict[str, Any]]
) -> list[int | None]:
    """The engine row each Sonarr episode is, or None for a new one: the row the id map
    names, else one at its number that no other episode holds. The map is read for every
    episode first, so a renumbered episode keeps its row."""
    rows: list[int | None] = []
    held: set[int] = set()
    for ep in episodes:
        arr_id = _positive(ep.get("id"))
        row = None if arr_id is None else _mapped_row(conn, "episode", arr_id, series_id)
        rows.append(None if row is None or row in held else row)
        held.update(() if row is None else (row,))
    free: dict[tuple[int | None, int | None], int] = {}
    for episode in conn.execute(
        "SELECT id, season_number, episode_number FROM engine_episodes"
        " WHERE series_id = ? ORDER BY id DESC",
        (series_id,),
    ):
        if episode["id"] not in held:
            free[episode["season_number"], episode["episode_number"]] = episode["id"]
    return [
        found
        if found is not None
        else free.pop((_number(ep.get("seasonNumber")), _number(ep.get("episodeNumber"))), None)
        for ep, found in zip(episodes, rows, strict=True)
    ]


def _refresh_episode(
    conn: sqlite3.Connection,
    series_id: int,
    ep: Mapping[str, Any],
    engine_episode: int | None,
    report: Report,
) -> int | None:
    """The Sonarr episode written to its engine row, *engine_episode*, or to a new one."""
    season, number = _number(ep.get("seasonNumber")), _number(ep.get("episodeNumber"))
    if season is None or number is None:
        return None
    if engine_episode is None:
        report.adopted("episode")
        return _adopt_episode(conn, series_id, ep)
    fields = {**_episode_fields(ep), "season_number": season, "episode_number": number}
    conn.execute(
        f"UPDATE engine_episodes SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
        (*fields.values(), engine_episode),
    )
    if (arr_id := _positive(ep.get("id"))) is not None:
        id_map.record(conn, "sonarr", "episode", arr_id, engine_episode)
    return engine_episode


_PARENT = {
    "episode": ("engine_episodes", "series_id"),
    "episodefile": ("engine_episode_files", "series_id"),
    "moviefile": ("engine_movie_files", "movie_id"),
}


def _mapped_row(conn: sqlite3.Connection, arr_kind: str, arr_id: int, title_id: int) -> int | None:
    """The engine row the id map names for the arr record, if it is still there and of
    *title_id*: a map row can outlive its engine row."""
    service = "radarr" if arr_kind == "moviefile" else "sonarr"
    engine_id = id_map.engine_id(conn, service, arr_kind, arr_id)
    if engine_id is None:
        return None
    table, parent = _PARENT[arr_kind]
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE id = ? AND {parent} = ?", (engine_id, title_id)
    ).fetchone()
    return None if row is None else engine_id


def _file_at(
    conn: sqlite3.Connection,
    table: str,
    parent: str,
    title_id: int,
    f: Mapping[str, Any],
    kept: set[int],
) -> int | None:
    """The title's file row at the arr file's path, not yet *kept* by this refresh: one the
    engine or Plex put there, or the arr imported again under the same name. It keeps its
    row, and so whatever names that row."""
    path = store.clean_relative_path(_text(f.get("relativePath")) or "")
    for row in conn.execute(
        f"SELECT id FROM {table} WHERE {parent} = ? AND relative_path = ? ORDER BY id",
        (title_id, path),
    ):
        if row["id"] not in kept:
            return int(row["id"])
    return None


def _rewrite_file(
    conn: sqlite3.Connection,
    table: str,
    file_id: int,
    f: Mapping[str, Any],
    now: str,
    report: Report,
    kind: q.Kind,
) -> None:
    """Rewrite a file row the arr still lists: renamed, upgraded in place, or as it was."""
    fields: dict[str, Any] = {
        "relative_path": store.clean_relative_path(_text(f.get("relativePath")) or ""),
        "added_at": _time(f.get("dateAdded")) or now,
        **_file_fields(report, f, kind),
    }
    was = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (file_id,)).fetchone()
    if any(was[k] != fields.get(k, was[k]) for k in ("size_bytes", "release_title")):
        # Another file than the one looked at: what was known of whose that was is not of this.
        fields |= {"other_show": None, "other_show_state": None, "other_show_why": None}
        if table == "engine_episode_files":
            fields["length_seconds"] = None
    conn.execute(
        f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
        (*fields.values(), file_id),
    )


def _drop_files(
    conn: sqlite3.Connection,
    service: str,
    parent: str,
    title_id: int,
    kept: set[int],
    report: Report,
) -> None:
    """Drop the title's file rows not in *kept*: the arr no longer lists them."""
    table, kind, arr_kind = (
        ("engine_episode_files", "episode", "episodefile")
        if service == "sonarr"
        else ("engine_movie_files", "movie", "moviefile")
    )
    gone = [
        row["id"]
        for row in conn.execute(f"SELECT id FROM {table} WHERE {parent} = ?", (title_id,))
        if row["id"] not in kept
    ]
    for file_id in gone:
        conn.execute(
            "DELETE FROM arr_id_map WHERE service = ? AND arr_kind = ? AND engine_id = ?",
            (service, arr_kind, file_id),
        )
        store.remove_file(conn, kind, file_id)
        report.adopted(f"{arr_kind} dropped")


def find_tmdb_ids(
    conn: sqlite3.Connection, data: Mapping[str, Any], tmdb: TmdbMetadataClient
) -> dict[int, int | str]:
    """TVDB id -> TMDB id, or why there is none, for each series Sonarr holds no TMDB id
    for and not yet adopted, as ``adopt_titles`` takes it.

    One TMDB call per series: run it with no write transaction open. Reads *conn* only.
    """
    found: dict[int, int | str] = {}
    stopped = ""
    for series in data.get("sonarr_series") or []:
        tvdb_id = _positive(series.get("tvdbId"))
        if _positive(series.get("tmdbId")) is not None or tvdb_id is None or tvdb_id in found:
            continue
        arr_id = _positive(series.get("id"))
        if arr_id is not None and _still_adopted(
            conn, "series", id_map.engine_id(conn, "sonarr", "series", arr_id), series
        ):
            continue
        if stopped:
            found[tvdb_id] = stopped
            continue
        try:
            tmdb_id = tmdb.find_by_tvdb(tvdb_id).series_tmdb_id
        except (TmdbAuthError, TmdbRateLimitedError) as exc:
            # Every later call would be refused the same way.
            stopped = found[tvdb_id] = f"TMDB stopped answering ({exc})"
            continue
        except TmdbError as exc:
            logger.warning("adopt_titles.tmdb_failed tvdb_id=%s error=%s", tvdb_id, exc)
            what = (
                "gave no answer mediaman can use"
                if isinstance(exc, TmdbResponseError)
                else "could not be reached"
            )
            found[tvdb_id] = f"TMDB {what} for TVDB id {tvdb_id}"
            continue
        found[tvdb_id] = tmdb_id if tmdb_id is not None else _NO_TMDB_SERIES.format(tvdb_id)
    return found


def _series_tmdb_id(series: Mapping[str, Any], tmdb_ids: Mapping[int, int | str] | None) -> int:
    found = _positive(series.get("tmdbId"))
    if found is not None:
        return found
    tvdb_id = _positive(series.get("tvdbId"))
    if tvdb_id is None:
        raise _LeftOut("no TMDB id and no TVDB id to find one by")
    if tmdb_ids is None:
        raise _Unresolved(f"no TMDB id, and no TMDB key to find one by TVDB id {tvdb_id}")
    looked_up = tmdb_ids.get(tvdb_id)
    if isinstance(looked_up, int):
        return looked_up
    if looked_up == _NO_TMDB_SERIES.format(tvdb_id):
        raise _LeftOut(f"no TMDB id; {looked_up}")
    raise _Unresolved(f"no TMDB id; {looked_up or f'TVDB id {tvdb_id} was not looked up'}")


def _episode_fields(ep: Mapping[str, Any]) -> dict[str, Any]:
    """The store's columns for a Sonarr episode, None where Sonarr gives no value."""
    return {
        "monitored": int(bool(ep.get("monitored"))),
        "absolute_number": _positive(ep.get("absoluteEpisodeNumber")),
        "scene_season": _number(ep.get("sceneSeasonNumber")),
        "scene_episode": _number(ep.get("sceneEpisodeNumber")),
        "scene_absolute": _positive(ep.get("sceneAbsoluteEpisodeNumber")),
        "tvdb_episode_id": _positive(ep.get("tvdbId")),
        "title": _text(ep.get("title")),
        "air_date_utc": _time(ep.get("airDateUtc")) or _text(ep.get("airDate")),
        "aired_on": _text(ep.get("airDate")),
        "runtime_minutes": _positive(ep.get("runtime")),
    }


def _adopt_episode(conn: sqlite3.Connection, series_id: int, ep: Mapping[str, Any]) -> int | None:
    season = _number(ep.get("seasonNumber"))
    number = _number(ep.get("episodeNumber"))
    if season is None or number is None:
        return None
    engine_episode = store.add_episode(
        conn, series_id, season, number, **_without_none(**_episode_fields(ep))
    )
    if (arr_id := _positive(ep.get("id"))) is not None:
        id_map.record(conn, "sonarr", "episode", arr_id, engine_episode)
    return engine_episode


# --- Movies --------------------------------------------------------------


def _adopt_movie(
    conn: sqlite3.Connection,
    movie: Mapping[str, Any],
    movie_file: Mapping[str, Any] | None,
    missing: str | None,
    now: str,
    profiles: Mapping[Any, int],
    report: Report,
) -> None:
    tmdb_id = _positive(movie.get("tmdbId"))
    if tmdb_id is None:
        raise _LeftOut("no TMDB id")
    root_id, relative = _location(conn, "movie", movie)
    if missing:
        # Left out whole: in the library without it, the movie would be fetched again.
        raise _Unresolved(f"its file {missing}")
    if conn.execute("SELECT 1 FROM engine_movies WHERE tmdb_id = ?", (tmdb_id,)).fetchone():
        raise _LeftOut(
            f"TMDB id {tmdb_id} is already another movie in the engine; its file was not copied"
        )
    movie_id = store.add_movie(
        conn,
        tmdb_id=tmdb_id,
        title=_text(movie.get("title")) or f"TMDB {tmdb_id}",
        now=_time(movie.get("added")) or now,
        **_without_none(
            imdb_id=_text(movie.get("imdbId")),
            sort_title=_text(movie.get("sortTitle")),
            year=_positive(movie.get("year")),
            original_language=_language_code(movie.get("originalLanguage")),
            runtime_minutes=_positive(movie.get("runtime")),
            monitored=int(bool(movie.get("monitored"))),
            root_folder_id=root_id,
            path=relative,
        ),
        **_library_and_profile(conn, root_id, profiles.get(_arr_profile(movie))),
    )
    id_map.record(conn, "radarr", "movie", movie["id"], movie_id)
    report.adopted("movie")
    for alt in movie.get("alternateTitles") or []:
        _alias(conn, "movie", movie_id, alt.get("title"), None)
    if movie_file is None:
        if movie.get("hasFile") or _positive(movie.get("movieFileId")):
            raise _Unresolved("the films app says it has a file but did not list it")
        return
    fields = _file_fields(report, movie_file, "movie")
    engine_file = store.add_movie_file(
        conn,
        movie_id,
        _text(movie_file.get("relativePath")) or "",
        _time(movie_file.get("dateAdded")) or now,
        **fields,
    )
    if (arr_id := _positive(movie_file.get("id"))) is not None:
        id_map.record(conn, "radarr", "moviefile", arr_id, engine_file)
    report.adopted("moviefile")


def _refresh_movie(
    conn: sqlite3.Connection,
    movie: Mapping[str, Any],
    movie_file: Mapping[str, Any] | None,
    missing: str | None,
    now: str,
    report: Report,
    *,
    engine_id: int,
) -> None:
    """Make the adopted movie *engine_id* what Radarr holds now: monitored or not, and its
    file. The file keeps its engine row while Radarr lists the same one. Its folder follows
    Radarr's, renamed or moved to another root folder."""
    if missing:
        raise _Unresolved(f"its file {missing}")
    conn.execute(
        "UPDATE engine_movies SET monitored = ?, file_id = NULL WHERE id = ?",
        (int(bool(movie.get("monitored"))), engine_id),
    )
    _relocate(conn, "movie", movie, engine_id)
    kept: set[int] = set()
    if movie_file is None:
        if movie.get("hasFile") or _positive(movie.get("movieFileId")):
            raise _Unresolved("the films app says it has a file but did not list it")
    else:
        arr_id = _positive(movie_file.get("id"))
        engine_file = (
            None if arr_id is None else _mapped_row(conn, "moviefile", arr_id, engine_id)
        ) or _file_at(conn, "engine_movie_files", "movie_id", engine_id, movie_file, kept)
        if engine_file is None:
            engine_file = store.add_movie_file(
                conn,
                engine_id,
                _text(movie_file.get("relativePath")) or "",
                _time(movie_file.get("dateAdded")) or now,
                **_file_fields(report, movie_file, "movie"),
            )
            if arr_id is not None:
                id_map.record(conn, "radarr", "moviefile", arr_id, engine_file)
            report.adopted("moviefile")
        else:
            if arr_id is not None:
                id_map.record(conn, "radarr", "moviefile", arr_id, engine_file)
            _rewrite_file(conn, "engine_movie_files", engine_file, movie_file, now, report, "movie")
            conn.execute(
                "UPDATE engine_movies SET file_id = ? WHERE id = ?", (engine_file, engine_id)
            )
        kept.add(engine_file)
    _drop_files(conn, "radarr", "movie_id", engine_id, kept, report)
    report.adopted("movie refreshed")


# --- Shared --------------------------------------------------------------


def _location(conn: sqlite3.Connection, kind: str, title: Mapping[str, Any]) -> tuple[int, str]:
    """The engine root folder the title's path lies in, and the path relative to it."""
    path = _text(title.get("path"))
    if path is None:
        raise _Unresolved("no path")
    path = posixpath.normpath(path)
    kinds = ("tv", "anime") if kind == "series" else ("movie",)
    # Root folders never overlap, so at most one holds the path.
    for row in conn.execute(
        f"SELECT id, path FROM engine_root_folders WHERE kind IN ({', '.join('?' * len(kinds))})",
        kinds,
    ):
        root = row["path"].rstrip("/")
        if path.startswith(root + "/"):
            relative = path[len(root) + 1 :]
            if not _can_be_stored(relative):
                raise _Unresolved("its folder has a name mediaman cannot use")
            return row["id"], relative
    raise _Unresolved(f"no engine root folder holds {path}; adopt the root folders first")


def _relocate(
    conn: sqlite3.Connection, kind: str, title: Mapping[str, Any], engine_id: int
) -> None:
    """Give the adopted title the root folder and folder the arr holds it in now. Moved to
    another root folder, it takes the Plex library set to that one, when exactly one is."""
    table = "engine_series" if kind == "series" else "engine_movies"
    root_id, relative = _location(conn, kind, title)
    was = conn.execute(f"SELECT root_folder_id FROM {table} WHERE id = ?", (engine_id,))
    moved = was.fetchone()[0] != root_id
    conn.execute(
        f"UPDATE {table} SET root_folder_id = ?, path = ? WHERE id = ?",
        (root_id, store.clean_relative_path(relative), engine_id),
    )
    if not moved:
        return
    conn.execute(
        f"UPDATE {table} SET plex_library_id = (SELECT plex_library_id"
        " FROM engine_library_settings WHERE root_folder_id = ?) WHERE id = ? AND (SELECT"
        " COUNT(*) FROM engine_library_settings WHERE root_folder_id = ?) = 1",
        (root_id, engine_id, root_id),
    )


def missing_root_folders(
    conn: sqlite3.Connection, data: Mapping[str, Any], here: Collection[str]
) -> dict[str, int]:
    """Each engine root folder that is not *here*, among the folders this process sees on
    disk, with how many titles in *data* it holds."""
    held: dict[int, int] = {}
    for kind, key in (("series", "sonarr_series"), ("movie", "radarr_movies")):
        for title in data.get(key) or []:
            try:
                root_id, _ = _location(conn, kind, title)
            except _Unresolved:
                continue
            held[root_id] = held.get(root_id, 0) + 1
    return {
        row["path"]: held.get(row["id"], 0)
        for row in conn.execute("SELECT id, path FROM engine_root_folders ORDER BY path")
        if row["path"] not in here
    }


def _library_and_profile(
    conn: sqlite3.Connection, root_id: int, profile_id: int | None
) -> dict[str, Any]:
    """The title's Plex library and its own profile, as store fields.

    The library is the one set to the title's root folder, when exactly one is. The title
    keeps a profile of its own only where it is not its library's, so a later change to
    the library's profile still reaches it; with no library to follow it always keeps it.
    With neither, it would never be searched, so it is left for a later run.
    """
    libraries = conn.execute(
        "SELECT plex_library_id, profile_id FROM engine_library_settings WHERE root_folder_id = ?",
        (root_id,),
    ).fetchall()
    fields: dict[str, Any] = {}
    library_profile = None
    if len(libraries) == 1:
        fields["plex_library_id"] = libraries[0]["plex_library_id"]
        library_profile = libraries[0]["profile_id"]
        if profile_id == library_profile:
            return fields
    if profile_id is not None:
        fields["profile_id"] = profile_id
    elif library_profile is None:
        raise _Unresolved(
            "no quality rules: its own could not be carried over and no Plex library is set"
            " to its root folder; it comes across once it has rules or that library is linked"
        )
    return fields


def _arr_profile(title: Mapping[str, Any]) -> Any:
    return title.get("qualityProfileId", title.get("profileId"))


def _alias(
    conn: sqlite3.Connection, kind: str, title_id: int, alias: object, season: int | None
) -> None:
    text = _text(alias)
    if text is not None and store.normalise_alias(text):
        store.add_alias(conn, kind, title_id, text, "migrated", season)


def _file_fields(report: Report, f: Mapping[str, Any], kind: q.Kind) -> dict[str, Any]:
    """The store's columns for an arr file: size, quality, revision, languages, HDR."""
    wrapper = f.get("quality") or {}
    arr_name = _text((wrapper.get("quality") or {}).get("name")) or ""
    scene_name = _text(f.get("sceneName"))
    named = scene_name or posixpath.basename(_text(f.get("relativePath")) or "")
    parsed = parse_quality(named, kind)
    quality = _QUALITIES.get(arr_name.casefold())
    if quality is None or quality == q.UNKNOWN:
        quality = parsed.quality
        if quality == q.UNKNOWN:
            report.unresolved(
                "quality", f"{f.get('relativePath')}: {arr_name or 'no quality'} kept as unknown"
            )
    revision = wrapper.get("revision") or {}
    dolby_vision, hdr = _dynamic_range(f.get("mediaInfo"), parsed.dolby_vision, parsed.hdr)
    size = f.get("size")
    return {
        "size_bytes": size if isinstance(size, int) and size >= 0 else 0,
        "quality_source": quality.source.name.lower(),
        "quality_resolution": quality.resolution,
        "quality_modifier": quality.modifier.name.lower(),
        "quality_name": quality.name,
        "quality_known": int(quality != q.UNKNOWN),
        "revision_version": _positive(revision.get("version")) or 1,
        "revision_real": int((_number(revision.get("real")) or 0) > 0),
        "dolby_vision": int(dolby_vision),
        "hdr": int(hdr),
        "languages": json.dumps(_languages(f)),
        "release_group": _text(f.get("releaseGroup")),
        "release_title": scene_name,
    }


def _dynamic_range(media_info: object, dolby_vision: bool, hdr: bool) -> tuple[bool, bool]:
    """Dolby Vision and HDR as the arr's media info read them, else as the name says."""
    if not isinstance(media_info, Mapping):
        return dolby_vision, hdr
    kind = _text(media_info.get("videoDynamicRangeType"))
    if kind is not None:
        words = {w.casefold() for w in kind.split()}
        return "dv" in words, bool(words & _HDR_TYPES)
    if "videoDynamicRange" in media_info:
        return dolby_vision, _text(media_info.get("videoDynamicRange")) == "HDR"
    return dolby_vision, hdr


def _languages(f: Mapping[str, Any]) -> list[str]:
    """The engine's codes for the file's languages (Sonarr v3 gives one, later both apps a list)."""
    entries = f.get("languages")
    if not isinstance(entries, list):
        entries = [f.get("language")]
    found: list[str] = []
    for entry in entries:
        code = _language_code(entry)
        if code is not None and code not in found:
            found.append(code)
    return found or [UNKNOWN_LANGUAGE]


def _language_code(entry: object) -> str | None:
    name = _text(entry.get("name")) if isinstance(entry, Mapping) else None
    if name is None:
        return None
    codes = [c for c in parse_languages(name) if c != UNKNOWN_LANGUAGE]
    return codes[0] if len(codes) == 1 else None


def _name(record: Mapping[str, Any]) -> str:
    title = _text(record.get("title")) or "untitled"
    year = _positive(record.get("year"))
    return f"{title} ({year})" if year else title


def _time(value: object) -> str | None:
    parsed = parse_iso_utc(value) if isinstance(value, str) else None
    return parsed.isoformat() if parsed else None


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _number(value: object) -> int | None:
    """A season or episode number: zero counts."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _positive(value: object) -> int | None:
    number = _number(value)
    return number if number else None


def _without_none(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}
