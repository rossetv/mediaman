"""Adopt the movies and shows already in Plex into the engine's library.

A fresh install with no Sonarr or Radarr has nothing in ``engine_`` tables yet, so the engine
would fetch what Plex already holds. This reads each Plex library whose engine settings name a
root folder and records its titles and files, so the engine owns them and never grabs them
again. What is wanted of the rest follows the library's ``monitor_new``: a movie is monitored
only under ``all``, and an episode as ``refresh_episodes`` monitors a new one.

It is safe to run again: a title the engine already tracks, by TMDB id, is left as it is, but
for the files it lacks. A movie or episode tracked with no file, such as one asked for before
the library was read, takes the file Plex has for it, and a download under way for it is
stopped: the import would put the new file in place of this one. What is wanted stays.
A title is adopted whole or not at all. One that cannot be (no TMDB id, no file under the root
folder or none on disk where its Plex path maps to, TMDB unreachable) is reported in the
summary, never raised, once per title. A title adopted without some of its files is listed
apart, once, as partly adopted; the engine episode such a file would have filled is left
unmonitored: it is in the library, so the engine must not fetch it again.

Plex numbers a show by TVDB, which can differ from TMDB's order. Where both sides give an air
date, a file is attached by number only when the dates agree within a day; otherwise to the one
episode that aired then, or to none.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.config_store import list_library_settings
from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata.numbering import plan_refresh
from mediaman.domain.engine.metadata.tmdb import TmdbError, TmdbMetadataClient, TmdbNotFoundError
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.platform.db import write_transaction

if TYPE_CHECKING:
    import sqlite3

    from mediaman.domain.library.metadata._plex_types import PlexSeasonItem
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Adopted:
    title: str
    kind: str  # "movie" or "series"
    files: int


@dataclass(frozen=True)
class Skipped:
    title: str
    reason: str


@dataclass
class AdoptSummary:
    adopted: list[Adopted] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    #: Titles adopted without some of their files; each did come across, so none is in *skipped*.
    partial: list[Skipped] = field(default_factory=list)


class _Unadoptable(Exception):
    """Raised inside a title's transaction to undo it, with the reason it is skipped."""


class _ListingFailed(Exception):
    """Plex could not list a library; the message is safe to show (no URL, no token)."""


def _listed(listing: Callable[[str], list[Any]], library: str) -> list[Any]:
    try:
        return listing(library)
    except Exception as exc:  # plexapi and requests raise many types; only the name is kept
        raise _ListingFailed(f"Plex could not list it ({type(exc).__name__})") from None


# A file Plex holds: (path as the engine sees it, size in bytes, path relative to the root).
_Found = tuple[str, int, list[str]]


def adopt_from_plex(
    conn: sqlite3.Connection,
    plex: PlexClient,
    tmdb: TmdbMetadataClient | None,
    *,
    now: str,
    from_plex: PathMapper | None = None,
) -> AdoptSummary:
    """Adopt the titles of every Plex library whose settings name a root folder.

    *tmdb* is needed for shows (their episodes come from TMDB, and a show Plex knows only by
    its TVDB id is found there); without it every show is skipped. *from_plex* maps a path as
    Plex sees it to the same path as mediaman does, when the two differ.
    """
    summary = AdoptSummary()
    mapper = from_plex or PathMapper([])
    for lib in list_library_settings(conn):
        library = lib["plex_library_id"]
        root = conn.execute(
            "SELECT id, path FROM engine_root_folders WHERE id = ?", (lib["root_folder_id"],)
        ).fetchone()
        if root is None:
            summary.skipped.append(Skipped(f"library {library}", "no root folder is set for it"))
            continue
        try:
            if lib["kind"] == "movie":
                for item in _listed(plex.get_movie_items, library):
                    adopt = partial(
                        _movie, conn, tmdb, lib, root, mapper, now, item, summary.partial
                    )
                    _record(summary, item["title"], adopt)
            else:
                for title, seasons in _by_show(_listed(plex.get_show_seasons, library)):
                    adopt = partial(
                        _series, conn, tmdb, lib, root, mapper, now, seasons, summary.partial
                    )
                    _record(summary, title, adopt)
        except _ListingFailed as exc:
            summary.skipped.append(Skipped(f"library {library}", str(exc)))
    return summary


def _record(summary: AdoptSummary, title: str, adopt: Callable[[], Adopted | str]) -> None:
    try:
        outcome = adopt()
    except TmdbError:
        outcome = "TMDB could not be read for it"
    except _Unadoptable as exc:
        outcome = str(exc)
    except ValueError as exc:
        outcome = f"the engine refused it: {exc}"
    if isinstance(outcome, str):
        summary.skipped.append(Skipped(title, outcome))
    else:
        summary.adopted.append(outcome)


def _by_show(seasons: Iterable[PlexSeasonItem]) -> list[tuple[str, list[PlexSeasonItem]]]:
    """Each show's seasons with its title; two shows sharing a title stay two."""
    shows: dict[str, list[PlexSeasonItem]] = {}
    for season in seasons:
        shows.setdefault(season["show_rating_key"], []).append(season)
    return [(group[0]["show_title"], group) for group in shows.values()]


def _on_disk(path: str) -> bool:
    return os.path.isfile(path)


def _below_root(root: str, mapper: PathMapper, path: str) -> list[str] | str:
    """The parts of *path* below *root*, as mediaman sees it, or why the file cannot be used.

    A file is used only where mediaman finds it on disk: a path mapped wrongly would otherwise
    point the title at a file that is not there.
    """
    try:
        mine = posixpath.normpath(mapper.map(posixpath.normpath(path)))
    except ValueError:
        return "is outside the root folder"
    if not mine.startswith("/"):
        return "is at a path mediaman cannot open, such as a Windows one"
    below = root.rstrip("/") + "/"
    if not mine.startswith(below):
        return "is outside the root folder"
    parts = [p for p in mine[len(below) :].split("/") if p]
    if len(parts) < 2:
        return "is loose in the root folder"
    if not _on_disk(mine):
        return f"is not on disk at {mine}"
    return parts


# A season's own folder, as Plex names it: "Season 01", "Series 2", "S03", "Specials".
_SEASON_FOLDER = re.compile(r"(?:season|series)[ ._-]*\d+|s\d{1,4}|specials", re.IGNORECASE)


def _show_parts(parts: list[str]) -> list[str]:
    """The parts of a show's own folder, from those of one of its files below the root.

    The show's folder holds the file, or the season folder that does: a library sorted into
    subfolders, such as Drama/Show (2019)/Season 01, keeps the subfolder in the show's path.
    Empty when the file sits in a season folder straight under the root.
    """
    folders = parts[:-1]
    if folders and _SEASON_FOLDER.fullmatch(folders[-1]):
        folders = folders[:-1]
    return folders


def _file_fields(path: str, size: int, kind: str) -> dict[str, Any]:
    name = posixpath.splitext(posixpath.basename(path))[0]
    parsed = parse_release(name, "movie" if kind == "movie" else "tv")
    quality = parsed.quality
    return {
        "size_bytes": size,
        "quality_source": quality.source.name.lower(),
        "quality_resolution": quality.resolution,
        "quality_modifier": quality.modifier.name.lower(),
        "quality_name": quality.name,
        "revision_version": parsed.revision.version,
        "revision_real": int(parsed.revision.real > 0),
        "dolby_vision": int(parsed.dolby_vision),
        "hdr": int(parsed.hdr),
        "languages": json.dumps(list(parsed.languages)),
        "release_group": parsed.release_group,
        "release_title": name,
        "quality_known": int(quality.name != UNKNOWN.name),
    }


@contextmanager
def _atomic(conn: sqlite3.Connection) -> Iterator[None]:
    """All of a title or none of it, also when the caller's transaction is already open."""
    with write_transaction(conn):
        conn.execute("SAVEPOINT adopt_plex_title")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK TO adopt_plex_title")
            conn.execute("RELEASE adopt_plex_title")
            raise
        conn.execute("RELEASE adopt_plex_title")


# A (season, episode, air day) a Plex file holds; either of the last two may be unknown.
_Place = tuple[int, int | None, date | None]
_SAME_DAY = timedelta(days=1)


def _added(item: Mapping[str, Any], now: str) -> str:
    """When Plex first had the item, as its files' arrival; *now* when Plex does not say. The
    engine dates a file by this, so a whole library adopted at once does not look new."""
    when = item.get("added_at")
    return when.isoformat() if isinstance(when, datetime) else now


def air_day(value: Any) -> date | None:
    """The calendar day of an air date given as a date, a datetime or an ISO string."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def match_episode(
    ids: dict[tuple[int, int], int],
    dated: dict[int, date],
    season: int,
    number: int | None,
    aired: date | None,
) -> tuple[int | None, int | None]:
    """(the engine episode a Plex place attaches to, the one it must not leave wanted).

    By number when the air dates agree within a day or either is unknown; else the one episode
    that aired then. A place that settles on none is blocked: the engine episode at its number
    is neither filed with the wrong file nor fetched again.
    """
    by_number = None if number is None else ids.get((season, number))
    if by_number is not None:
        theirs = dated.get(by_number)
        if aired is None or theirs is None or abs(theirs - aired) <= _SAME_DAY:
            return by_number, None
    if aired is None:
        return None, None
    same = [i for i, d in dated.items() if abs(d - aired) <= _SAME_DAY]
    return (same[0], None) if len(same) == 1 else (None, by_number)


def _first_reason(reasons: list[str], fallback: str) -> str:
    """Why a title could not be adopted, from the reasons of its files: the first, with how
    many more there are."""
    if not reasons:
        return fallback
    more = len(reasons) - 1
    return reasons[0] + (f" (and {more} more {'file' if more == 1 else 'files'})" if more else "")


def _left_out(title: str, reasons: list[str]) -> Skipped:
    """The one line for a title adopted without some of its files."""
    n = len(reasons)
    return Skipped(title, f"{n} {'file was' if n == 1 else 'files were'} left out ({reasons[0]})")


def _tracked(conn: sqlite3.Connection, table: str, tmdb_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM {table} WHERE tmdb_id = ?", (tmdb_id,)
    ).fetchone()
    return row


# --- A tracked title's missing files -------------------------------------

_OPEN_STEPS = state.IMPORT_STEPS[:-1]
_OPEN_STEP = (
    "EXISTS (SELECT 1 FROM engine_import_steps p WHERE p.grab_id = g.id"
    f" AND p.step IN ({', '.join('?' for _ in _OPEN_STEPS)}))"
)


def being_imported(conn: sqlite3.Connection, kind: str, title_id: int) -> bool:
    """Whether a download of the title (*kind* a grab's, ``"movie"`` or ``"tv"``) is being put
    in the library now, so that its folder and its files must be left alone."""
    row = conn.execute(
        f"SELECT 1 FROM engine_grabs g WHERE g.kind = ? AND g.title_id = ?"
        f" AND (g.state = 'importing' OR {_OPEN_STEP}) LIMIT 1",
        (kind, title_id, *_OPEN_STEPS),
    ).fetchone()
    return row is not None


def movie_lacks_file(conn: sqlite3.Connection, movie_id: int, *, idle: bool = True) -> bool:
    """Whether the movie has no file and was not evicted; *idle*, nor a download under way."""
    active = (
        " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.movie_id = m.id AND i.active)"
    )
    row = conn.execute(
        "SELECT 1 FROM engine_movies m WHERE m.id = ? AND m.file_id IS NULL"
        " AND m.evicted_at IS NULL" + (active if idle else ""),
        (movie_id,),
    ).fetchone()
    return row is not None


def episodes_lacking_files(
    conn: sqlite3.Connection, series_id: int, *, idle: bool = True
) -> set[int]:
    """The series' episodes with no file, in seasons not evicted; *idle*, those with no
    download under way."""
    active = (
        " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.episode_id = e.id AND i.active)"
    )
    rows = conn.execute(
        "SELECT e.id FROM engine_episodes e LEFT JOIN engine_seasons n"
        " ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE e.series_id = ? AND e.file_id IS NULL AND n.evicted_at IS NULL"
        + (active if idle else ""),
        (series_id,),
    )
    return {row[0] for row in rows}


def stop_downloads(
    conn: sqlite3.Connection,
    now: str,
    *,
    movie_id: int | None = None,
    episode_ids: Iterable[int] = (),
) -> None:
    """Stop the downloads under way for a movie or episodes whose file is in the library
    already. The watcher then takes them out of the download client; what else a season's
    download was for is searched for again. One being imported goes on. No transaction may be
    open, else nothing is stopped."""
    if conn.in_transaction:
        return
    grabs: set[int] = set()
    for column, item in [("movie_id", movie_id), *(("episode_id", e) for e in episode_ids)]:
        grabs.update(
            row[0]
            for row in conn.execute(
                f"SELECT g.id FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"
                f" WHERE i.{column} = ? AND i.active AND g.state != 'importing' AND NOT {_OPEN_STEP}",
                (item, *_OPEN_STEPS),
            )
        )
    for grab_id in sorted(grabs):
        try:
            state.set_grab_state(conn, grab_id, "cancelled", now, error="it is in the library")
        except ValueError:
            logger.info("the download of grab %s moved on, so it is not stopped", grab_id)


def _fill_movie(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    lib: dict[str, Any],
    root: sqlite3.Row,
    now: str,
    item: Any,
    found: _Found,
) -> Adopted | str:
    """Give the tracked movie, which has no file, the one Plex has."""
    path, size, parts = found
    stop_downloads(conn, now, movie_id=row["id"])
    with _atomic(conn):
        if not movie_lacks_file(conn, row["id"]) or being_imported(conn, "movie", row["id"]):
            return "already tracked"
        _place(conn, "engine_movies", row, lib, root, "/".join(parts[:-1]))
        store.add_movie_file(
            conn, row["id"], parts[-1], _added(item, now), **_file_fields(path, size, "movie")
        )
    return Adopted(row["title"], "movie", 1)


def _place(
    conn: sqlite3.Connection,
    table: str,
    row: sqlite3.Row,
    lib: dict[str, Any],
    root: sqlite3.Row,
    folder: str,
) -> None:
    """Put a tracked title with no file in the folder its files are in. Under another root
    folder than it was to go in, it is of the library there."""
    conn.execute(
        f"UPDATE {table} SET plex_library_id = CASE WHEN root_folder_id IS ?"
        " THEN COALESCE(plex_library_id, ?) ELSE ? END, root_folder_id = ?, path = ? WHERE id = ?",
        (
            root["id"],
            lib["plex_library_id"],
            lib["plex_library_id"],
            root["id"],
            store.clean_relative_path(folder),
            row["id"],
        ),
    )


def _fill_series(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    lib: dict[str, Any],
    root: sqlite3.Row,
    now: str,
    held: dict[str, tuple[int, list[str], list[_Place]]],
    folder: str,
    added: dict[int, str],
) -> Adopted | str:
    """Give the tracked series' episodes that have no file the ones Plex has, where they are
    in the series' own folder; one with no file at all is put in *folder*, theirs."""
    series_id = row["id"]
    rows = store.list_episodes(conn, series_id)
    numbered = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
    dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
    empty = all(e["file_id"] is None for e in rows)
    if not empty and row["root_folder_id"] != root["id"]:
        return "already tracked"
    home = folder if empty else row["path"]
    lacking = episodes_lacking_files(conn, series_id, idle=False)
    fits: dict[str, list[int]] = {}
    for path, (_, parts, places) in held.items():
        matched = [match_episode(numbered, dated, *place)[0] for place in places]
        ids = [i for i in dict.fromkeys(matched) if i in lacking]
        if ids and "/".join(_show_parts(parts)) == home:
            fits[path] = ids
            lacking.difference_update(ids)
    if not fits or being_imported(conn, "tv", series_id):
        return "already tracked"
    stop_downloads(conn, now, episode_ids=[i for ids in fits.values() for i in ids])
    with _atomic(conn):
        lacking = episodes_lacking_files(conn, series_id)
        still = {path: [i for i in ids if i in lacking] for path, ids in fits.items()}
        still = {path: ids for path, ids in still.items() if ids}
        if not still or being_imported(conn, "tv", series_id):
            return "already tracked"
        if empty:
            _place(conn, "engine_series", row, lib, root, home)
        for path, ids in still.items():
            size, parts, places = held[path]
            store.add_episode_file(
                conn,
                ids,
                posixpath.relpath("/".join(parts), home),
                min((added[s] for s, _, _ in places), default=now),
                **_file_fields(path, size, "tv"),
            )
    return Adopted(row["title"], "series", len(still))


def _movie(
    conn: sqlite3.Connection,
    tmdb: TmdbMetadataClient | None,
    lib: dict[str, Any],
    root: sqlite3.Row,
    mapper: PathMapper,
    now: str,
    item: Any,
    partial: list[Skipped],
) -> Adopted | str:
    tmdb_id = item["tmdb_id"]
    if tmdb_id is None:
        return "Plex has no TMDB id for it"
    row = _tracked(conn, "engine_movies", tmdb_id)
    if row is not None and not movie_lacks_file(conn, row["id"], idle=False):
        return "already tracked"
    title = item["title"]
    found: list[_Found] = []
    dropped: list[str] = []
    for tracked in item["tracked_files"]:
        path, size = tracked["path"], tracked["size"]
        parts = _below_root(root["path"], mapper, path)
        if isinstance(parts, str):
            dropped.append(f"file {parts}")
        else:
            found.append((path, size, parts))
    if not found:
        return _first_reason(dropped, "no file in a folder of its own under the root folder")
    path, size, parts = max(found, key=lambda f: f[1])
    if row is not None:
        return _fill_movie(conn, row, lib, root, now, item, (path, size, parts))
    dropped.extend(
        "file is not the movie's largest" for other_path, _, _ in found if other_path != path
    )
    info = None
    if tmdb is not None:
        try:
            info = tmdb.movie(tmdb_id)
        except TmdbNotFoundError:
            pass  # TMDB has no such movie: the Plex data is all there is, and worth adopting
        except TmdbError:
            # adopting without the details would make the next run call it tracked, for good
            return "TMDB unavailable, try again"
    with _atomic(conn):
        movie_id = store.add_movie(
            conn,
            tmdb_id=tmdb_id,
            title=item["title"],
            now=now,
            year=item["year"] or (info.year if info else None),
            imdb_id=info.imdb_id if info else None,
            original_language=info.original_language if info else None,
            plex_library_id=lib["plex_library_id"],
            root_folder_id=root["id"],
            # The folder the file is in: under a library sorted into subfolders, such as
            # Action/Film (2020), the subfolder is not the film's own.
            path="/".join(parts[:-1]),
            monitored=int(lib["monitor_new"] == "all"),
        )
        if info is not None:
            store.set_title_runtime(conn, "movie", movie_id, info.runtime_minutes)
            for alt in info.alt_titles:
                store.add_alias(conn, "movie", movie_id, alt.title, "tmdb", alt.season_number)
        store.add_movie_file(
            conn, movie_id, parts[-1], _added(item, now), **_file_fields(path, size, "movie")
        )
    if dropped:
        partial.append(_left_out(title, dropped))
    return Adopted(item["title"], "movie", 1)


def _series(
    conn: sqlite3.Connection,
    tmdb: TmdbMetadataClient | None,
    lib: dict[str, Any],
    root: sqlite3.Row,
    mapper: PathMapper,
    now: str,
    seasons: list[PlexSeasonItem],
    partial: list[Skipped],
) -> Adopted | str:
    first = seasons[0]
    tmdb_id = first["tmdb_id"]
    row = None if tmdb_id is None else _tracked(conn, "engine_series", tmdb_id)
    if tmdb is None and row is None:
        return "no TMDB key is set, so its episodes cannot be listed"
    if tmdb is not None and tmdb_id is None and first["tvdb_id"] is not None:
        tmdb_id = tmdb.find_by_tvdb(first["tvdb_id"]).series_tmdb_id
    if tmdb_id is None:
        return "Plex has no TMDB id for it, and TMDB has none for its TVDB id"
    row = row or _tracked(conn, "engine_series", tmdb_id)
    if row is not None and not episodes_lacking_files(conn, row["id"], idle=False):
        return "already tracked"
    # Each file once, with the (season, episode, air date) it holds and its parts below the root.
    held: dict[str, tuple[int, list[str], list[_Place]]] = {}
    # Files Plex holds that cannot be attached at all, with the places they stand for.
    loose: dict[str, tuple[str, list[_Place]]] = {}
    for season in seasons:
        sizes = {f["path"]: f["size"] for f in season["tracked_files"]}
        for episode in season["episodes"]:
            path = episode["path"]
            if not path:  # Plex lists the episode but holds no file for it
                continue
            place = (
                season["season_number"],
                episode["number"],
                air_day(cast("Mapping[str, Any]", episode).get("air_date")),
            )
            parts = _below_root(root["path"], mapper, path)
            if isinstance(parts, str) or episode["number"] is None:
                why = parts if isinstance(parts, str) else "has no episode number"
                loose.setdefault(path, (why, []))[1].append(place)
                continue
            if not _show_parts(parts):
                loose.setdefault(path, ("is in no folder of the show's own", []))[1].append(place)
                continue
            held.setdefault(path, (sizes.get(path, 0), parts, []))[2].append(place)
    unattached = [f"file {why}" for why, _ in loose.values()]
    if not held:
        return _first_reason(unattached, "no file in a folder of its own under the root folder")
    folder = Counter("/".join(_show_parts(parts)) for _, parts, _ in held.values()).most_common(1)[
        0
    ][0]
    # Plex dates a season, not each episode: the newest episode's arrival.
    added = {s["season_number"]: _added(s, now) for s in seasons}
    if row is not None:
        return _fill_series(conn, row, lib, root, now, held, folder, added)
    assert tmdb is not None  # without it only a tracked series comes this far
    info = tmdb.series(tmdb_id)
    series_type = lib["series_type_default"]
    plan = plan_refresh(info, "tmdb", series_type=series_type)
    attached = 0
    with _atomic(conn):
        series_id = store.add_series(
            conn,
            tmdb_id=tmdb_id,
            title=info.title,
            now=now,
            series_type=series_type,
            monitor_new=lib["monitor_new"],
            tvdb_id=info.tvdb_id or first["tvdb_id"],
            imdb_id=info.imdb_id,
            year=info.year or first["year"],
            original_language=info.original_language,
            status=info.status,
            runtime_minutes=plan.runtime_minutes,
            plex_library_id=lib["plex_library_id"],
            root_folder_id=root["id"],
            path=folder,
        )
        for alt in info.alt_titles:
            store.add_alias(conn, "series", series_id, alt.title, "tmdb", alt.season_number)
        store.refresh_episodes(conn, series_id, plan.episodes, now)
        rows = store.list_episodes(conn, series_id)
        episode_ids = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
        dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
        taken: set[int] = set()
        aside: set[int] = set()
        dropped: list[str] = []
        for _, places in loose.values():
            for place in places:
                aside.update(i for i in match_episode(episode_ids, dated, *place) if i)
        for path, (size, parts, places) in held.items():
            when = min((added[s] for s, _, _ in places), default=now)
            matches = [match_episode(episode_ids, dated, *place) for place in places]
            matched = list(dict.fromkeys(m for m, _ in matches if m))
            blocked = {b for _, b in matches if b}
            ids = [i for i in matched if i not in taken]
            aside.update(blocked)
            own = "/".join(_show_parts(parts)) == folder
            if not own or not ids:
                if not matched and blocked:
                    why = "has air dates that disagree with the episodes TMDB lists"
                elif not matched:
                    why = "matches no episode TMDB lists"
                elif not own:
                    why = "is in a second folder of the show"
                    aside.update(matched)
                else:
                    why = "another file already holds its episode"
                dropped.append(f"file {why}")
                continue
            if blocked:
                dropped.append("file holds numbers whose air dates disagree with TMDB's")
            taken.update(ids)
            store.add_episode_file(
                conn,
                ids,
                posixpath.relpath("/".join(parts), folder),
                when,
                **_file_fields(path, size, "tv"),
            )
            attached += 1
        if not attached:
            raise _Unadoptable(
                _first_reason(
                    unattached + dropped, "none of its files matches an episode TMDB lists"
                )
            )
        # Plex has a file for these; wanting them would fetch what the library already holds.
        store.set_episodes_monitored(conn, aside - taken, False)
    if unattached or dropped:
        partial.append(_left_out(info.title, unattached + dropped))
    return Adopted(info.title, "series", attached)
