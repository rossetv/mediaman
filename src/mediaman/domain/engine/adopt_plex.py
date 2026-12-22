"""Adopt the movies and shows already in Plex into the engine's library.

A fresh install with no Sonarr or Radarr has nothing in ``engine_`` tables yet, so the engine
would fetch what Plex already holds. This reads each Plex library whose engine settings name a
root folder and records its titles and files, so the engine owns them and never grabs them
again. What is wanted of the rest follows the library's ``monitor_new``: a movie is monitored
only under ``all``, and an episode as ``refresh_episodes`` monitors a new one.

It is safe to run again: a title the engine already tracks, by TMDB id, is left as it is, but
for the files it lacks. A movie or episode tracked with no file, such as one asked for before
the library was read, takes the file Plex has for it, and a download under way for it is
stopped: the import would put the new file in place of this one. That file is then what was
asked for: a better copy is wanted only where the library follows everything. An episode Plex
has in another folder than the show's is not wanted either, and that is said.
A title is adopted whole or not at all. One that cannot be (no TMDB id, no file under the root
folder or none on disk where its Plex path maps to, folders its show's own cannot be told from)
is reported in the summary, never raised, once per title. What may be there at another reading
(TMDB unreachable, a library Plex could not list, whose disk does not answer or of which no
title was found on disk) is reported apart, as still owed. A title adopted without some of its files is listed
apart, once, as partly adopted; the engine episode such a file would have filled is left
unmonitored: it is in the library, so the engine must not fetch it again.

Plex numbers a show by TVDB, which can differ from TMDB's order. Where both sides give an air
date, a file is attached by number only when the dates agree within a day; otherwise to the one
episode that aired then, or to none.
"""

from __future__ import annotations

import contextlib
import json
import logging
import posixpath
import re
import sqlite3
import unicodedata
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
from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.engine.metadata.numbering import plan_refresh
from mediaman.domain.engine.metadata.tmdb import (
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbNotFoundError,
)
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.platform.db import write_transaction

if TYPE_CHECKING:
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
    #: Titles and libraries that could not be read this time and may be at another.
    owed: list[Skipped] = field(default_factory=list)
    #: Specials left out, as nothing shows which of TMDB's each one is.
    specials: int = 0


class _Lost(str):
    """Why a title was skipped where none of its files is on disk as Plex says."""


@dataclass
class _Library:
    """One Plex library as it is read."""

    settings: dict[str, Any]
    name: str
    root: sqlite3.Row
    mapper: PathMapper
    now: str
    summary: AdoptSummary
    #: Folders that hold files of more than one show, so are no show's own.
    shared: set[str] = field(default_factory=set)
    lost: list[Skipped] = field(default_factory=list)
    #: Whether any title's file was found where Plex says.
    found: bool = False


class _Unadoptable(Exception):
    """Raised inside a title's transaction to undo it, with the reason it is skipped."""


class _ListingFailed(Exception):
    """Plex could not list a library; the message is safe to show (no URL, no token)."""


def _listed(listing: Callable[[str], list[Any]], library: str) -> list[Any]:
    try:
        return listing(library)
    except Exception as exc:  # plexapi and requests raise many types; only the name is kept
        raise _ListingFailed(f"Plex could not list it ({type(exc).__name__})") from None


# A file Plex holds: (path as Plex sees it, size in bytes, path relative to the root).
_Found = tuple[str, int, list[str]]

ALREADY = "already tracked"
#: How many times in a row TMDB may fail before the reading stops asking it.
_TMDB_FAILURES = 5


class _Tmdb:
    """The TMDB client, asked no more once it refuses the token or fails several times in a
    row: each title would wait for it in vain."""

    def __init__(self, client: TmdbMetadataClient) -> None:
        self._client = client
        self._failed = 0

    def __getattr__(self, name: str) -> Any:
        ask = getattr(self._client, name)

        def asked(*args: Any) -> Any:
            if self._failed >= _TMDB_FAILURES:
                raise TmdbError("TMDB is not asked again")
            try:
                answer = ask(*args)
            except TmdbNotFoundError:
                self._failed = 0
                raise
            except TmdbError as exc:
                self._failed += _TMDB_FAILURES if isinstance(exc, TmdbAuthError) else 1
                raise
            self._failed = 0
            return answer

        return asked


def adopt_from_plex(
    conn: sqlite3.Connection,
    plex: PlexClient,
    tmdb: TmdbMetadataClient | None,
    *,
    now: str,
    from_plex: PathMapper | None = None,
    names: Mapping[str, str] | None = None,
) -> AdoptSummary:
    """Adopt the titles of every Plex library whose settings name a root folder.

    *tmdb* is needed for shows (their episodes come from TMDB, and a show Plex knows only by
    its TVDB id is found there); without it every show is skipped. *from_plex* maps a path as
    Plex sees it to the same path as mediaman does, when the two differ. *names* are the
    libraries' own, by id, for the summary.
    """
    summary = AdoptSummary()
    asked: Any = _Tmdb(tmdb) if tmdb is not None else None
    for settings in list_library_settings(conn):
        plex_id = settings["plex_library_id"]
        name = (names or {}).get(plex_id) or f"library {plex_id}"
        root = conn.execute(
            "SELECT id, path FROM engine_root_folders WHERE id = ?", (settings["root_folder_id"],)
        ).fetchone()
        if root is None:
            summary.skipped.append(Skipped(name, "no root folder is set for it"))
            continue
        lib = _Library(settings, name, root, from_plex or PathMapper([]), now, summary)
        try:
            if settings["kind"] == "movie":
                for item in _listed(plex.get_movie_items, plex_id):
                    _record(lib, item["title"], partial(_movie, conn, asked, lib, item))
            else:
                listing = partial(plex.get_show_seasons, specials=True)
                shows = _by_show(_listed(listing, plex_id))
                lib.shared = _shared_folders(lib, shows)
                for title, seasons in shows:
                    _record(lib, title, partial(_series, conn, asked, lib, seasons))
        except _ListingFailed as exc:
            summary.owed.append(Skipped(name, str(exc)))
        except on_disk.DiskSilent as exc:
            summary.owed.append(Skipped(name, str(exc)))
            lib.lost.clear()
        if lib.found:
            summary.skipped.extend(lib.lost)
        elif lib.lost:
            n = len(lib.lost)
            none = "its one title is not" if n == 1 else f"none of its {n} titles is"
            why = f"{none} in {root['path']} as Plex says ({lib.lost[0].reason})"
            summary.owed.append(Skipped(name, why))
    return summary


def _record(lib: _Library, title: str, adopt: Callable[[], Adopted | str]) -> None:
    summary = lib.summary
    try:
        try:
            outcome = adopt()
        except sqlite3.IntegrityError:
            # Asked for by a person while TMDB was: it is tracked by now.
            outcome = adopt()
    except TmdbError:
        summary.owed.append(Skipped(title, "TMDB could not be read for it"))
        return
    except _Unadoptable as exc:
        outcome = str(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        outcome = f"the engine refused it: {exc}"
    if isinstance(outcome, _Lost):
        lib.lost.append(Skipped(title, str(outcome)))
    elif isinstance(outcome, str):
        summary.skipped.append(Skipped(title, outcome))
    else:
        summary.adopted.append(outcome)


def _by_show(seasons: Iterable[PlexSeasonItem]) -> list[tuple[str, list[PlexSeasonItem]]]:
    """Each show's seasons with its title; two shows sharing a title stay two."""
    shows: dict[str, list[PlexSeasonItem]] = {}
    for season in seasons:
        shows.setdefault(season["show_rating_key"], []).append(season)
    return [(group[0]["show_title"], group) for group in shows.values()]


def _below_root(lib: _Library, path: str) -> tuple[str, list[str]] | str:
    """*path*, as Plex sees it, where mediaman does, with its parts below the root folder; or
    why the file cannot be used. Looks at no disk."""
    try:
        mine = posixpath.normpath(lib.mapper.map(posixpath.normpath(path)))
    except ValueError:
        return _OUTSIDE
    if not mine.startswith("/"):
        return "is at a path mediaman cannot open, such as a Windows one"
    below = lib.root["path"].rstrip("/") + "/"
    if not mine.startswith(below):
        return _OUTSIDE
    parts = [p for p in mine[len(below) :].split("/") if p]
    return (mine, parts) if len(parts) > 1 else "is loose in the root folder"


_OUTSIDE = "is outside the root folder"


def _unusable(root: str, sizes: Mapping[str, int]) -> dict[str, str]:
    return on_disk.unusable(root, sizes)


# --- A show's own folder --------------------------------------------------

# A season's own folder, as Plex names it: "Season 01", "Series 2", "S03", "Specials".
_SEASON_FOLDER = re.compile(r"(?:season|series)[ ._-]*\d+|s\d{1,4}|specials", re.IGNORECASE)
_SEASON_WORDS = (
    "season|series|staffel|saison|temporada|stagione|seizoen|sezon|sezona|säsong|sesong|sæson|kausi"
)


def _folders(path: list[str]) -> str:
    return "/".join(path)


def _words(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", text.casefold()).replace("'", "").replace("’", "")
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return set(re.findall(r"[^\W_]+", plain)) - {"and"}


def _named_after(folder: str, titles: Iterable[str]) -> bool:
    """Whether the folder's name holds every word of one of the show's titles."""
    words = _words(folder)
    return any(title and title <= words for title in map(_words, titles))


def _is_of_season(folder: str, season: int) -> bool:
    """Whether the folder's name says it holds that season: "Staffel 1", "Season 1 (2019)",
    "Example.Show.S01.1080p-GRP", "01"."""
    n = f"0*{season}(?!\\d)"
    return bool(
        _SEASON_FOLDER.fullmatch(folder)
        or re.fullmatch(f"0*{season}", folder)
        or re.search(
            rf"(?:{_SEASON_WORDS})[ ._-]*{n}|(?<![^\W_])s{n}(?![ ._-]*e\d)", folder, re.IGNORECASE
        )
    )


def _shared_folders(lib: _Library, shows: list[tuple[str, list[PlexSeasonItem]]]) -> set[str]:
    """The folders below the root that hold files of more than one of the library's shows."""
    whose: dict[str, object] = {}
    shared: set[str] = set()
    for _, seasons in shows:
        first = seasons[0]
        show = first["tmdb_id"] or f"tvdb {first['tvdb_id'] or first['show_rating_key']}"
        held = {posixpath.dirname(e["path"]) for s in seasons for e in s["episodes"] if e["path"]}
        for folder in held:
            where = _below_root(lib, f"{folder}/file")
            parts = [] if isinstance(where, str) else where[1][:-1]
            for depth in range(1, len(parts) + 1):
                if whose.setdefault(_folders(parts[:depth]), show) != show:
                    shared.add(_folders(parts[:depth]))
    return shared


def _show_folder(
    held: Mapping[str, _Held], titles: Iterable[str], shared: set[str]
) -> list[str] | None:
    """The show's own folder below the root, as its parts; None when it cannot be told.

    It is the one all its files share, where each folder in it holds one season, and which no
    other show's files are in. Of a show kept in two folders it is the one most files are in,
    told by plainly named season folders.
    """
    titles = list(titles)
    placed = [
        (parts[:-1], season)
        for _, parts, places in held.values()
        for season in {s for s, _, _ in places if s}
    ]
    if not placed:
        return None
    whole = _common_folder(placed, titles, shared)
    if whole is not None:
        return whole
    everything = posixpath.commonpath([_folders(folders) for folders, _ in placed])
    if everything and _named_after(posixpath.basename(everything), titles):
        return None  # the show's folder, but its seasons are mixed or another show's are there
    plain = Counter(tuple(f[:-1] if _SEASON_FOLDER.fullmatch(f[-1]) else f) for f, _ in placed if f)
    most = list(plain.most_common(1)[0][0])
    inside = [(f, s) for f, s in placed if f[: len(most)] == most]
    if not most or any(_is_of_season(most[-1], s) for _, s in inside):
        return None
    return _common_folder(inside, titles, shared)


def _common_folder(
    placed: list[tuple[list[str], int]], titles: list[str], shared: set[str]
) -> list[str] | None:
    shared_by_all = posixpath.commonpath([_folders(folders) for folders, _ in placed])
    if not shared_by_all or shared_by_all in shared:
        return None
    common = shared_by_all.split("/")
    below: dict[str, set[int]] = {}
    for folders, season in placed:
        if len(folders) > len(common):
            below.setdefault(folders[len(common)], set()).add(season)
    if any(len(seasons) > 1 for seasons in below.values()):
        return None
    seasons = {season for _, season in placed}
    named = _named_after(common[-1], titles)
    if len(seasons) > 1:
        # A folder of genres, say, whose folders are each a season of the one show in it.
        return None if below and not named and _all_named(below, titles) else common
    # One season alone: the folder shared may be the season's, inside the show's.
    (season,) = seasons
    of_season = _is_of_season(common[-1], season)
    if len(common) == 1:
        return None if of_season and not named else common
    parent = common[:-1]
    if of_season or (not named and _named_after(parent[-1], titles)):
        return None if _folders(parent) in shared else parent
    return common if named else None


def _all_named(folders: Iterable[str], titles: list[str]) -> bool:
    return all(_named_after(folder, titles) for folder in folders)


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
# A file's (size, parts below the root, places).
_Held = tuple[int, list[str], list[_Place]]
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
    that aired then. A number the engine does not list may be of an episode it does not know
    yet, so only one aired that very day is meant by it. A place that settles on none is
    blocked: the engine episode at its number is neither filed with the wrong file nor fetched
    again. A special is known only by number and date together.
    """
    by_number = None if number is None else ids.get((season, number))
    if season == 0:
        theirs = None if by_number is None else dated.get(by_number)
        sure = aired is not None and theirs is not None and abs(theirs - aired) <= _SAME_DAY
        return (by_number if sure else None), None
    if by_number is not None:
        theirs = dated.get(by_number)
        if aired is None or theirs is None or abs(theirs - aired) <= _SAME_DAY:
            return by_number, None
    if aired is None:
        return None, None
    apart = timedelta(0) if by_number is None else _SAME_DAY
    same = [i for i, d in dated.items() if abs(d - aired) <= apart]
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


def _want_no_more(
    conn: sqlite3.Connection, now: str, series_id: int, episode_ids: set[int]
) -> None:
    """Want these episodes no more: Plex has them, in a folder that is not their show's."""
    if not episode_ids:
        return
    stop_downloads(conn, now, episode_ids=sorted(episode_ids))
    with write_transaction(conn):
        still = episode_ids & episodes_lacking_files(conn, series_id)
        store.set_episodes_monitored(conn, still, False)


def _movie_file(conn: sqlite3.Connection, movie_id: int) -> str | None:
    """Where the tracked movie's file is recorded to be."""
    row = conn.execute(
        "SELECT f.relative_path FROM engine_movies m JOIN engine_movie_files f ON f.id = m.file_id"
        " WHERE m.id = ?",
        (movie_id,),
    ).fetchone()
    folder = store.get_title_path(conn, "movie", movie_id)
    return None if row is None or folder is None else posixpath.join(folder, row[0])


def _another_copy(lib: _Library) -> str:
    return f"mediaman has it in another folder; the copy in {lib.name} is left as it is"


def _fill_movie(
    conn: sqlite3.Connection, lib: _Library, row: sqlite3.Row, item: Any, found: _Found
) -> Adopted | str:
    """Give the tracked movie, which has no file, the one Plex has."""
    path, size, parts = found
    stop_downloads(conn, lib.now, movie_id=row["id"])
    with _atomic(conn):
        if not movie_lacks_file(conn, row["id"]) or being_imported(conn, "movie", row["id"]):
            return ALREADY
        _place(conn, "engine_movies", row, lib, _folders(parts[:-1]))
        if lib.settings["monitor_new"] != "all":
            conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (row["id"],))
        store.add_movie_file(
            conn, row["id"], parts[-1], _added(item, lib.now), **_file_fields(path, size, "movie")
        )
    return Adopted(row["title"], "movie", 1)


def _place(
    conn: sqlite3.Connection, table: str, row: sqlite3.Row, lib: _Library, folder: str
) -> None:
    """Put a tracked title with no file in the folder its files are in. Under another root
    folder than it was to go in, it is of the library there."""
    library, root_id = lib.settings["plex_library_id"], lib.root["id"]
    conn.execute(
        f"UPDATE {table} SET plex_library_id = CASE WHEN root_folder_id IS ?"
        " THEN COALESCE(plex_library_id, ?) ELSE ? END, root_folder_id = ?, path = ? WHERE id = ?",
        (root_id, library, library, root_id, store.clean_relative_path(folder), row["id"]),
    )


def _fill_series(
    conn: sqlite3.Connection,
    lib: _Library,
    row: sqlite3.Row,
    held: dict[str, _Held],
    outside: list[_Place],
    home: list[str] | None,
    added: dict[int, str],
) -> Adopted | str:
    """Give the tracked series' episodes that have no file the ones Plex has, where they are
    in the series' own folder; one with no file at all is put in *home*, theirs. Episodes Plex
    has elsewhere, *outside* the root folder too, are not wanted: the copy there is enough."""
    series_id, now = row["id"], lib.now
    rows = store.list_episodes(conn, series_id)
    numbered = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
    dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
    empty = all(e["file_id"] is None for e in rows)
    if not empty:
        same_root = row["root_folder_id"] == lib.root["id"] and row["path"]
        home = row["path"].split("/") if same_root else None
    lacking = episodes_lacking_files(conn, series_id, idle=False)
    fits: dict[str, list[int]] = {}
    elsewhere: set[int] = set()
    for path, (_, parts, places) in held.items():
        ids = _episodes_at(numbered, dated, places) & lacking
        if home is None or parts[: len(home)] != home:
            elsewhere |= ids
        elif ids:
            fits[path] = sorted(ids)
            lacking -= ids
        lib.summary.specials += _specials_missed(numbered, dated, places)
    elsewhere |= _episodes_at(numbered, dated, outside)
    elsewhere &= lacking
    if being_imported(conn, "tv", series_id):
        return ALREADY
    _want_no_more(conn, now, series_id, elsewhere)
    if elsewhere:
        n = len(elsewhere)
        what = "1 episode is" if n == 1 else f"{n} episodes are"
        why = f"{what} in another folder in {lib.name}, left there and not fetched"
        lib.summary.partial.append(Skipped(row["title"], why))
    if not fits:
        return ALREADY
    assert home is not None
    stop_downloads(conn, now, episode_ids=[i for ids in fits.values() for i in ids])
    with _atomic(conn):
        lacking = episodes_lacking_files(conn, series_id)
        kept = {path: [i for i in ids if i in lacking] for path, ids in fits.items()}
        still = {path: ids for path, ids in kept.items() if ids}
        if not still or being_imported(conn, "tv", series_id):
            return ALREADY
        if empty:
            _place(conn, "engine_series", row, lib, _folders(home))
        for path, still_lacking in still.items():
            size, parts, places = held[path]
            record_file(
                conn,
                series_id,
                still_lacking,
                _folders(parts[len(home) :]),
                min((added[s] for s, _, _ in places), default=now),
                **_file_fields(path, size, "tv"),
            )
        if lib.settings["monitor_new"] != "all":
            store.set_episodes_monitored(conn, [i for ids in still.values() for i in ids], False)
    return Adopted(row["title"], "series", len(still))


def record_file(
    conn: sqlite3.Connection,
    series_id: int,
    episode_ids: list[int],
    relative_path: str,
    now: str,
    **fields: Any,
) -> int:
    """Record the file for its episodes; one recorded already, for another episode it holds, is
    linked to these too. Joins the caller's transaction."""
    row = conn.execute(
        "SELECT id FROM engine_episode_files WHERE series_id = ? AND relative_path = ?"
        " AND id IN (SELECT file_id FROM engine_episodes WHERE series_id = ?)",
        (series_id, store.clean_relative_path(relative_path), series_id),
    ).fetchone()
    if row is None:
        return store.add_episode_file(conn, episode_ids, relative_path, now, **fields)
    conn.executemany(
        "UPDATE engine_episodes SET file_id = ? WHERE id = ?", [(row[0], i) for i in episode_ids]
    )
    return int(row[0])


def _episodes_at(
    ids: dict[tuple[int, int], int], dated: dict[int, date], places: Iterable[_Place]
) -> set[int]:
    return {i for place in places if (i := match_episode(ids, dated, *place)[0]) is not None}


def _specials_missed(
    ids: dict[tuple[int, int], int], dated: dict[int, date], places: Iterable[_Place]
) -> int:
    return sum(1 for p in places if p[0] == 0 and match_episode(ids, dated, *p)[0] is None)


def _movie(
    conn: sqlite3.Connection, tmdb: TmdbMetadataClient | None, lib: _Library, item: Any
) -> Adopted | str:
    tmdb_id = item["tmdb_id"]
    if tmdb_id is None:
        return "Plex has no TMDB id for it"
    title = item["title"]
    row = _tracked(conn, "engine_movies", tmdb_id)
    dropped: list[str] = []
    places: dict[str, _Found] = {}
    for tracked in item["tracked_files"]:
        path, size = tracked["path"], tracked["size"]
        where = _below_root(lib, path)
        if isinstance(where, str):
            dropped.append(f"file {where}")
        else:
            places[where[0]] = (path, size, where[1])
    if row is not None and not movie_lacks_file(conn, row["id"], idle=False):
        ours = _movie_file(conn, row["id"])
        if ours in places:
            lib.found = True
        elif ours is not None and item["tracked_files"]:
            lib.summary.partial.append(Skipped(title, _another_copy(lib)))
        return ALREADY
    wrong = _unusable(lib.root["path"], {mine: size for mine, (_, size, _) in places.items()})
    dropped.extend(f"file {why}" for why in wrong.values())
    found = [f for mine, f in places.items() if mine not in wrong]
    if not found:
        reason = _first_reason(dropped, "no file in a folder of its own under the root folder")
        return _Lost(reason) if wrong else reason
    lib.found = True
    path, size, parts = max(found, key=lambda f: f[1])
    if row is not None:
        return _fill_movie(conn, lib, row, item, (path, size, parts))
    dropped.extend(
        "file is not the movie's largest" for other_path, _, _ in found if other_path != path
    )
    info = None
    if tmdb is not None:
        # Without its details, adopted all the same, the next reading would call it tracked for
        # good; so a TMDB that does not answer leaves it for that one.
        with contextlib.suppress(TmdbNotFoundError):  # Plex's data is worth adopting then
            info = tmdb.movie(tmdb_id)
    with _atomic(conn):
        movie_id = store.add_movie(
            conn,
            tmdb_id=tmdb_id,
            title=item["title"],
            now=lib.now,
            year=item["year"] or (info.year if info else None),
            imdb_id=info.imdb_id if info else None,
            original_language=info.original_language if info else None,
            plex_library_id=lib.settings["plex_library_id"],
            root_folder_id=lib.root["id"],
            # The folder the file is in: under a library sorted into subfolders, such as
            # Action/Film (2020), the subfolder is not the film's own.
            path=_folders(parts[:-1]),
            monitored=int(lib.settings["monitor_new"] == "all"),
        )
        if info is not None:
            store.set_title_runtime(conn, "movie", movie_id, info.runtime_minutes)
            for alt in info.alt_titles:
                store.add_alias(conn, "movie", movie_id, alt.title, "tmdb", alt.season_number)
        store.add_movie_file(
            conn, movie_id, parts[-1], _added(item, lib.now), **_file_fields(path, size, "movie")
        )
    if dropped:
        lib.summary.partial.append(_left_out(title, dropped))
    return Adopted(item["title"], "movie", 1)


def _held_files(
    lib: _Library, seasons: list[PlexSeasonItem]
) -> tuple[dict[str, _Held], dict[str, tuple[str, list[_Place]]], bool]:
    """Each file of the show once, with the (season, episode, air date) it holds and its parts
    below the root; those that cannot be attached at all, with why; and whether any was looked
    for on disk in vain."""
    held: dict[str, _Held] = {}
    loose: dict[str, tuple[str, list[_Place]]] = {}
    mine: dict[str, str] = {}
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
            where = _below_root(lib, path)
            if isinstance(where, str) or episode["number"] is None:
                why = where if isinstance(where, str) else "has no episode number"
                loose.setdefault(path, (why, []))[1].append(place)
                continue
            mine[where[0]] = path
            held.setdefault(path, (sizes.get(path, 0), where[1], []))[2].append(place)
    wrong = _unusable(
        lib.root["path"], {full: held[path][0] for full, path in mine.items() if path in held}
    )
    for full, why in wrong.items():
        loose[mine[full]] = (why, held.pop(mine[full])[2])
    return held, loose, bool(wrong)


def _series(
    conn: sqlite3.Connection,
    tmdb: TmdbMetadataClient | None,
    lib: _Library,
    seasons: list[PlexSeasonItem],
) -> Adopted | str:
    first = seasons[0]
    if all(s["season_number"] == 0 for s in seasons):
        return "Plex has only specials of it"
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
        return _whole_series_kept(conn, lib, row, seasons)
    held, loose, lost = _held_files(lib, seasons)
    unattached = [f"file {why}" for why, _ in loose.values()]
    # Plex dates a season, not each episode: the newest episode's arrival.
    added = {s["season_number"]: _added(s, lib.now) for s in seasons}
    lib.found = lib.found or bool(held)
    titles = [first["show_title"]]
    if not held and lost:
        return _Lost(_first_reason(unattached, ""))
    if row is not None:
        home = _show_folder(held, [*titles, row["title"]], lib.shared)
        # A file that is not where Plex says is no copy to count on; one out of the root is.
        outside = [p for why, places in loose.values() if why == _OUTSIDE for p in places]
        return _fill_series(conn, lib, row, held, outside, home, added)
    if not held:
        return _first_reason(unattached, "no file in a folder of its own under the root folder")
    assert tmdb is not None  # without it only a tracked series comes this far
    info = tmdb.series(tmdb_id)
    home = _show_folder(
        held, [*titles, info.title, *(a.title for a in info.alt_titles)], lib.shared
    )
    if home is None:
        return "mediaman cannot tell which folder is the show's own, so it is left as it is"
    series_type = lib.settings["series_type_default"]
    plan = plan_refresh(info, "tmdb", series_type=series_type)
    attached = missed = 0
    with _atomic(conn):
        series_id = store.add_series(
            conn,
            tmdb_id=tmdb_id,
            title=info.title,
            now=lib.now,
            series_type=series_type,
            monitor_new=lib.settings["monitor_new"],
            tvdb_id=info.tvdb_id or first["tvdb_id"],
            imdb_id=info.imdb_id,
            year=info.year or first["year"],
            original_language=info.original_language,
            status=info.status,
            runtime_minutes=plan.runtime_minutes,
            plex_library_id=lib.settings["plex_library_id"],
            root_folder_id=lib.root["id"],
            path=_folders(home),
        )
        for alt in info.alt_titles:
            store.add_alias(conn, "series", series_id, alt.title, "tmdb", alt.season_number)
        store.refresh_episodes(conn, series_id, plan.episodes, lib.now)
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
            when = min((added[s] for s, _, _ in places), default=lib.now)
            matches = [match_episode(episode_ids, dated, *place) for place in places]
            matched = list(dict.fromkeys(m for m, _ in matches if m))
            blocked = {b for _, b in matches if b}
            ids = [i for i in matched if i not in taken]
            aside.update(blocked)
            missed += _specials_missed(episode_ids, dated, places)
            own = parts[: len(home)] == home
            if not own or not ids:
                if not matched and all(season == 0 for season, _, _ in places):
                    continue  # counted with the specials left out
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
                conn, ids, _folders(parts[len(home) :]), when, **_file_fields(path, size, "tv")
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
    lib.summary.specials += missed
    if unattached or dropped:
        lib.summary.partial.append(_left_out(info.title, unattached + dropped))
    return Adopted(info.title, "series", attached)


def _whole_series_kept(
    conn: sqlite3.Connection, lib: _Library, row: sqlite3.Row, seasons: list[PlexSeasonItem]
) -> str:
    """A show tracked with every file, said to be a second copy where Plex's are elsewhere."""
    folder = store.get_title_path(conn, "series", row["id"])
    paths = [e["path"] for s in seasons for e in s["episodes"] if e["path"]]
    here = [w[0] for path in paths if not isinstance(w := _below_root(lib, path), str)]
    if folder is not None and any(mine.startswith(folder + "/") for mine in here):
        lib.found = True
    elif folder is not None and paths:
        lib.summary.partial.append(Skipped(row["title"], _another_copy(lib)))
    return ALREADY
