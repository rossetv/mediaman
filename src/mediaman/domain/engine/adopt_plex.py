"""Adopt the movies and shows already in Plex into the engine's library.

A fresh install with no Sonarr or Radarr has nothing in ``engine_`` tables yet, so the engine
would fetch what Plex already holds. This reads each Plex library whose engine settings name a
root folder and records its titles and files, so the engine owns them and never grabs them
again. A library on several disks is read in each of its root folders, and a file elsewhere than
its title says its own place. What is wanted of the rest follows the library's ``monitor_new``:
a movie is monitored only under ``all``, and an episode as ``refresh_episodes`` monitors a new
one. With ``record_only``, nothing more of a title found here is wanted until somebody asks.
TMDB lists some shows twice, so one Plex names by another TMDB id than the engine does is known
by its TVDB id and name: see ``tracked``. A file on record for one title, or in the folder of one
show, is never recorded for another. A tracked title passes it over, and wants what it did; a new
one is adopted without it, and left out where it has no other file.
A show Plex's record has as anime is taken as anime, whatever its library's series type.

It is safe to run again: a title the engine already tracks is left as it is, but
for the files it lacks. A movie or episode tracked with no file, such as one asked for before
the library was read, takes the file Plex has for it, and a download under way for it is
stopped: the import would put the new file in place of this one. That file is then what was
asked for: a better copy is wanted only where the library follows everything. An episode Plex
has in another folder than the show's is not wanted either. Only a file seen
on a disk does any of this: one Plex merely remembers changes nothing of what was asked for.

A title is adopted whole or not at all. One that cannot be (no TMDB id, no file under the root
folder or none on disk where its Plex path maps to, folders its show's own cannot be told from)
is reported in the summary, never raised, once per title. What may be there at another reading
(TMDB unreachable, a library Plex could not list, whose disk does not answer or many of whose
files are missing) is reported apart, as still owed; what is missing still after a week is not
owed any longer. Where a title is adopted without some of its files, the engine episode such a
file would have filled is left unmonitored in a show nobody asked for: fetched, it might be a
second copy.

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
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.config_store import list_library_settings
from mediaman.domain.engine.decide.whose import name_of
from mediaman.domain.engine.library import on_disk, presence, store
from mediaman.domain.engine.library import places as disks
from mediaman.domain.engine.metadata.numbering import RefreshPlan, plan_refresh
from mediaman.domain.engine.metadata.tmdb import (
    TmdbAuthError,
    TmdbError,
    TmdbMetadataClient,
    TmdbNotFoundError,
    TmdbResponseError,
)
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.domain.engine.release.series_type import library_type
from mediaman.platform.db import write_transaction

if TYPE_CHECKING:
    from mediaman.domain.engine.metadata.types import SeriesInfo
    from mediaman.domain.library.metadata._plex_types import PlexSeasonItem
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Skipped:
    title: str
    reason: str
    #: The id of the Plex library where the whole of it is meant, else empty.
    library: str = ""


@dataclass
class AdoptSummary:
    skipped: list[Skipped] = field(default_factory=list)
    #: Titles and libraries that could not be read this time and may be at another.
    owed: list[Skipped] = field(default_factory=list)
    #: The titles in *owed* because a download of them kept starting; another reading soon
    #: after may take them.
    late: int = 0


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
    #: Whether a title new to the engine is only recorded: nothing more of it is then wanted.
    record_only: bool = False
    #: Every root folder the library has titles in, ``root`` first: the others are on other disks.
    roots: list[sqlite3.Row] = field(default_factory=list)
    #: Those of *roots* whose disk is away, and the paths a move has under way or has yet to
    #: clear: no file there is taken.
    away: set[str] = field(default_factory=set)
    moving: set[str] = field(default_factory=set)
    #: How many files of each of the library's shows every folder below the root holds.
    whose: dict[str, Counter[str]] = field(default_factory=dict)
    #: The shows Plex knows that have a folder named after them somewhere inside each folder.
    homes: dict[str, set[str]] = field(default_factory=dict)
    #: The key of each show that has a TVDB id, by that id and its name.
    keys: dict[tuple[int, str], str] = field(default_factory=dict)
    #: The key a show new to the engine goes by where another such has the very same files, by
    #: its rating key: that other's.
    twins: dict[str, str] = field(default_factory=dict)
    lost: list[Skipped] = field(default_factory=list)
    #: How many of its files are where Plex says, those the engine has already included; how
    #: many are not; and how many could not be looked for, by why. And why the first of those
    #: not found is not there.
    there: int = 0
    missing: int = 0
    not_looked_for: Counter[str] = field(default_factory=Counter)
    first_missing: str = ""
    #: How many files were left for another reading: Plex gives them no size, so nothing shows
    #: they are whole, and the download under way would replace one recorded now.
    put_off: int = 0
    #: When each thing an earlier reading left owed was first found so; and what this one does.
    owed_since: Mapping[str, str] = field(default_factory=dict)
    still_owed: dict[str, str] = field(default_factory=dict)
    #: Folders whose disk did not answer.
    silent: set[str] = field(default_factory=set)

    def is_overdue(self, what: str) -> bool:
        """Whether *what* could not be read a week ago either, so that it is no longer owed. A
        first time told by a clock that was wrong says nothing: the week starts now."""
        since, now = (
            datetime.fromisoformat(t) for t in (self.owed_since.get(what, self.now), self.now)
        )
        if since.year < _FIRST_YEAR or since > now:
            since = now
        self.still_owed[what] = since.isoformat()
        return now - since >= _GIVE_UP_AFTER


class _Unadoptable(Exception):
    """Raised inside a title's transaction to undo it, with the reason it is skipped."""


class _ListingFailed(Exception):
    """Plex could not list a library; the message is safe to show (no URL, no token)."""


def _listed(listing: Callable[[str], list[Any]], library: str) -> list[Any]:
    try:
        return listing(library)
    except Exception as exc:  # plexapi and requests raise many types; only the name is kept
        logger.warning("adopt_plex.unlisted library=%s error=%s", library, type(exc).__name__)
        raise _ListingFailed("Plex could not list it") from None


# A file Plex holds: (path as Plex sees it, size in bytes, path relative to the root).
_Found = tuple[str, int, list[str]]

ALREADY = "already tracked"
#: How often downloads are stopped for one write, as one may start between the two.
TRIES = 3
#: How long what is missing is waited for, from one reading to another.
_GIVE_UP_AFTER = timedelta(days=7)
#: No reading was made before this year: a clock that says so is wrong.
_FIRST_YEAR = 2026
#: The ``engine_meta`` key of what is owed: ``{library id: {what: first found so}}``, as JSON.
_OWED_KEY = "plex_reading_owed"
#: The ``engine_meta`` key of how many files each library's last reading did not find, as JSON.
_MISSING_KEY = "plex_reading_missing"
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
    whole: bool = True,
    record_only: bool = False,
) -> AdoptSummary:
    """Adopt the titles of every Plex library whose settings name a root folder.

    *tmdb* is needed for shows (their episodes come from TMDB, and a show Plex knows only by
    its TVDB id is found there); without it every show is skipped. *from_plex* maps a path as
    Plex sees it to the same path as mediaman does, when the two differ. *names* is every
    library Plex lists now, by id, with its name. Where *plex* does not list the *whole* of each
    library, what is known of the last reading that did stays as it is. With *record_only*,
    nothing more of a title new to the engine is wanted, whatever its library follows.
    """
    summary = AdoptSummary()
    owed_before, missing_before = _kept(conn, _OWED_KEY), _kept(conn, _MISSING_KEY)
    missing_now: dict[str, int] = {}
    owed_now: dict[str, Mapping[str, str]] = {}
    asked: Any = _Tmdb(tmdb) if tmdb is not None else None
    folders, moving = disks.folders(conn), _moving(conn)
    rows = conn.execute("SELECT id, path FROM engine_root_folders ORDER BY id").fetchall()
    away = set(presence.away(conn)) if any(len(f) > 1 for f in folders.values()) else set()
    for settings in list_library_settings(conn):
        plex_id = settings["plex_library_id"]
        name = (names or {}).get(plex_id) or f"library {plex_id}"
        root = conn.execute(
            "SELECT id, path FROM engine_root_folders WHERE id = ?", (settings["root_folder_id"],)
        ).fetchone()
        if root is None:
            summary.skipped.append(Skipped(name, "no root folder is set for it", plex_id))
            continue
        if names and plex_id not in names:
            summary.skipped.append(Skipped(name, "Plex no longer has this library", plex_id))
            continue
        before = owed_now[plex_id] = owed_before.get(plex_id, {})
        missing_now[plex_id] = missing_before.get(plex_id, 0)
        lib = _Library(
            settings,
            name,
            root,
            from_plex or PathMapper([]),
            now,
            summary,
            record_only=record_only,
            owed_since=before,
        )
        mine = folders.get(plex_id, [])
        lib.roots = [root, *(r for r in rows if r["path"] in mine and r["id"] != root["id"])]
        lib.away, lib.moving = away, moving
        try:
            if settings["kind"] == "movie":
                for item in _listed(plex.get_movie_items, plex_id):
                    _record(lib, item["title"], partial(_movie, conn, asked, lib, item))
            else:
                listing = partial(plex.get_show_seasons, specials=True)
                shows = _by_show(_listed(listing, plex_id))
                _note_folders(conn, lib, shows)
                for title, seasons in shows:
                    _record(lib, title, partial(_series, conn, asked, lib, seasons))
        except (_ListingFailed, on_disk.DiskSilent) as exc:
            summary.owed.append(Skipped(name, str(exc)))
            continue
        missing_now[plex_id] = _say_missing(lib) + lib.put_off
        owed_now[plex_id] = lib.still_owed
    if not whole:
        return summary
    with write_transaction(conn):
        for key, kept in ((_OWED_KEY, owed_now), (_MISSING_KEY, missing_now)):
            conn.execute(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
                (key, json.dumps({lib: what for lib, what in kept.items() if what})),
            )
    return summary


def _kept(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (key,)).fetchone()
    return {} if row is None else cast("dict[str, Any]", json.loads(row[0]))


def _moving(conn: sqlite3.Connection) -> set[str]:
    """The paths that belong to a move: both ends of one under way, and the copy one that ended
    has yet to clear away."""
    paths: set[str] = set()
    for state_, files in conn.execute("SELECT state, files FROM engine_moves"):
        for one in json.loads(files):
            if state_ in ("queued", "copying", "copied", "switched"):
                paths.update((one["from"], one["to"]))
            elif one.get("made"):
                paths.add(one["from"] if state_ == "done" else one["to"])
    return paths


def files_not_found(conn: sqlite3.Connection) -> int:
    """How many files the last reading of Plex left out because they were not where Plex says,
    or could not be told whole: while there are any, another reading may bring them in, whatever
    is still owed."""
    return sum(_kept(conn, _MISSING_KEY).values())


def holds_files(conn: sqlite3.Connection) -> bool:
    """Whether the engine has a file of any film or show."""
    (held,) = conn.execute(
        "SELECT EXISTS(SELECT 1 FROM engine_movie_files)"
        " OR EXISTS(SELECT 1 FROM engine_episode_files)"
    ).fetchone()
    return bool(held)


def _say_missing(lib: _Library) -> int:
    """List the titles none of whose files is there. Where so many of the library's files are
    missing that a disk may be out, or its folder is a wrong one, the library is owed instead,
    for a week at most. Returns how many files another reading may find."""
    root, missing, plex_id = lib.root["path"], lib.missing, lib.settings["plex_library_id"]
    misplaced = sum(lib.not_looked_for[why] for why in (_OUTSIDE, _WINDOWS))
    if lib.not_looked_for and not missing and not lib.there:
        missing = lib.not_looked_for.total()
        lib.first_missing = next(iter(lib.not_looked_for))
        if not misplaced:
            # Each title says why it was left out; no disk or other folder would help.
            if lib.not_looked_for[_LOOSE]:
                why = f"its files lie loose in {root}; put each in a folder of its own there"
                lib.summary.skipped.append(Skipped(lib.name, why, plex_id))
            return missing
    total = missing + lib.there
    if on_disk.too_many_missing(missing, lib.there):
        if total == 1:
            which = "its one file is not"
        elif lib.there == 0:
            which = f"none of its {total} files is"
        else:
            which = f"{missing} of its {total} files are not"
        why = f"{which} in {root} as Plex says (the first file {lib.first_missing})"
        if not lib.is_overdue(root):
            why += (
                ". Read it again once that disk is back, or its folder put right; what a reading"
                " a week from now does not find either is left out"
            )
            lib.summary.owed.append(Skipped(lib.name, why))
            return missing
        why += ". It was so a week ago too"
        lib.summary.skipped.append(Skipped(lib.name, why, plex_id))
    lib.summary.skipped.extend(lib.lost)
    return missing


def _record(lib: _Library, title: str, adopt: Callable[[], str | None]) -> None:
    summary = lib.summary
    try:
        try:
            outcome = adopt()
        except sqlite3.IntegrityError:
            # Asked for by a person while TMDB was: it is tracked by now.
            outcome = adopt()
    except TmdbNotFoundError:
        outcome = "TMDB has it no longer under the id Plex gives"
    except TmdbError as exc:
        # An answer that makes no sense may be all TMDB ever has for this title.
        if isinstance(exc, TmdbResponseError) and lib.is_overdue(title):
            outcome = "TMDB's answer for it could not be used, for a week now"
        else:
            summary.owed.append(Skipped(title, "TMDB could not be read for it"))
            return
    except _Unadoptable as exc:
        outcome = str(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        logger.warning("adopt_plex.not_saved title=%r error=%s", title, exc)
        outcome = "mediaman could not save it"
    if isinstance(outcome, _Lost):
        lib.lost.append(Skipped(title, str(outcome)))
    elif outcome is not None:  # else it is adopted or owed
        summary.skipped.append(Skipped(title, outcome))


def _by_show(seasons: Iterable[PlexSeasonItem]) -> list[tuple[str, list[PlexSeasonItem]]]:
    """Each show's seasons with its title; two shows sharing a title stay two. In the order of
    their rating keys, so that the same one of two with the same files is always the first."""
    shows: dict[str, list[PlexSeasonItem]] = {}
    for season in seasons:
        shows.setdefault(season["show_rating_key"], []).append(season)
    in_order = sorted(shows, key=lambda key: (len(key), key))
    return [(shows[key][0]["show_title"], shows[key]) for key in in_order]


def _as_mediaman_sees(lib: _Library, path: str) -> str:
    """*path*, as Plex sees it, where mediaman does; empty where that cannot be told."""
    try:
        return posixpath.normpath(lib.mapper.map(posixpath.normpath(path)))
    except ValueError:
        return ""


_UNDER_ANOTHER = "mediaman has its files under another title"
_LEFT = "it left the library, and mediaman knows it by another name than Plex"
_ANOTHERS = "is another title's"


def composed(path: str) -> str:
    """*path* as it is compared: some disks list an accent apart from its letter."""
    return unicodedata.normalize("NFC", path)


def _spellings(path: str) -> set[str]:
    """What *path* may be on record as, to look it up by index."""
    return {path, composed(path), unicodedata.normalize("NFD", path)}


def of_another(
    conn: sqlite3.Connection,
    kind: str,
    paths: Iterable[str],
    title_id: int | None = None,
    own: Iterable[str] = (),
) -> set[str]:
    """Which of *paths*, as mediaman sees them, are another title's than the film (*kind*
    ``"movie"``) or show (``"episode"``) *title_id*, None for one not tracked: on record for it
    or, of a show, in its folder. *own* are the folders this show seems to have: one inside
    another show's is its own, unless a file of another is on record there."""
    at = {path: composed(path) for path in paths}
    table, files, title = (
        ("engine_movies", "engine_movie_files", "movie_id")
        if kind == "movie"
        else ("engine_series", "engine_episode_files", "series_id")
    )
    # Every name a title's folder around one of these may be on record by, looked up by index.
    names = {
        form
        for folder in {posixpath.dirname(path) for path in at}
        for parts in [folder.split("/")]
        for start in range(len(parts))
        for end in range(start + 1, len(parts) + 1)
        for form in _spellings("/".join(parts[start:end]))
    }
    found = conn.execute(
        f"SELECT id FROM {table} WHERE path IN (SELECT value FROM json_each(?1))"
        f" UNION SELECT {title} FROM {files} WHERE folder IN (SELECT value FROM json_each(?1))",
        (json.dumps(list(names)),),
    ).fetchall()
    on_record: dict[str, set[int]] = {}
    folders: dict[str, set[int]] = {}
    for (found_id,) in found:
        for path, folder in conn.execute(
            "SELECT path, rtrim(root, '/') || '/' || folder FROM engine_file_places"
            " WHERE kind = ? AND title_id = ?",
            (kind, found_id),
        ):
            on_record.setdefault(composed(path), set()).add(found_id)
            if kind == "episode":  # films may share a folder
                folders.setdefault(composed(folder), set()).add(found_id)
        if kind == "episode" and (home := store.get_title_path(conn, "series", found_id)):
            folders.setdefault(composed(home), set()).add(found_id)
    not_mine = [path for path, holders in on_record.items() if title_id not in holders]
    mine = [
        folder
        for folder in map(composed, own)
        if not any(path.startswith(folder + "/") for path in not_mine)
    ]
    theirs = set()
    for path, here in at.items():
        holders = on_record.get(here)
        if holders is None:
            nearest = max((f for f in folders if here.startswith(f + "/")), key=len, default="")
            if any(here.startswith(f + "/") and len(f) > len(nearest) for f in mine):
                continue
            holders = folders.get(nearest, set())
        if holders and title_id not in holders:
            theirs.add(path)
    return theirs


def _of_another_show(
    conn: sqlite3.Connection,
    lib: _Library,
    paths: Iterable[str],
    folders: Mapping[int, list[str]],
    series_id: int | None,
) -> set[str]:
    """``of_another`` of *paths* as Plex sees them, for a show that seems to have *folders*, by
    root folder id."""
    mine = {_as_mediaman_sees(lib, path): path for path in paths}
    roots = {r["id"]: r["path"] for r in lib.roots}
    own = [posixpath.join(roots[i], *folder) for i, folder in folders.items()]
    return {mine[path] for path in of_another(conn, "episode", mine, series_id, own)}


def _root_of(lib: _Library, path: str) -> sqlite3.Row | None:
    """The library's root folder that *path*, as mediaman sees it, is in; the innermost."""
    holding = [r for r in lib.roots if path.startswith(r["path"].rstrip("/") + "/")]
    return max(holding, key=lambda r: len(r["path"]), default=None)


def _below_root(lib: _Library, path: str) -> tuple[str, list[str]] | str:
    """*path*, as Plex sees it, where mediaman does, with its parts below its root folder; or
    why the file cannot be used. Looks at no disk."""
    mine = _as_mediaman_sees(lib, path)
    if mine and not mine.startswith("/"):
        return _WINDOWS
    root = _root_of(lib, mine)
    if root is None:
        return _OUTSIDE
    try:
        parts = store.clean_relative_path(mine[len(root["path"].rstrip("/")) + 1 :]).split("/")
    except ValueError:
        return "has a name mediaman cannot use, such as one with a backslash"
    return (mine, parts) if len(parts) > 1 else _LOOSE


_OUTSIDE = "is outside the root folder"
_WINDOWS = "is at a path mediaman cannot open, such as a Windows one"
_LOOSE = "is loose in the root folder"


def _unusable(root: str, sizes: Mapping[str, int]) -> dict[str, str]:
    return on_disk.unusable(root, sizes)


def _not_to_take(lib: _Library, sizes: Mapping[str, int]) -> dict[str, str]:
    """Which of a title's files, by their path here with the size Plex gives, must not be taken
    for it, and why. Every file of a film or a show recorded for it has passed here."""
    wrong: dict[str, str] = {}
    for root in lib.roots:
        held = {p: size for p, size in sizes.items() if _root_of(lib, p) is root}
        if not held:
            continue
        try:
            if root["path"] in lib.silent:
                raise on_disk.DiskSilent(root["path"])
            wrong |= _unusable(root["path"], held)
        except on_disk.DiskSilent:
            # A disk that does not answer holds up its own files alone.
            if len(lib.roots) == 1:
                raise
            lib.silent.add(root["path"])
            wrong |= {p: f"is on a disk that does not answer, at {p}" for p in held}
    if wrong and not lib.missing:
        lib.first_missing = next(iter(wrong.values()))
    lib.there += len(sizes) - len(wrong)
    lib.missing += len(wrong)
    return wrong


def _seen_outside(lib: _Library, sizes: Mapping[str, int]) -> set[str]:
    """Which files outside the root folder, by their path here, are there. One whose disk does
    not answer is not known to be."""
    by_mount: dict[str, dict[str, int]] = {}
    for path, size in sizes.items():
        by_mount.setdefault("/".join(path.split("/")[:3]), {})[path] = size
    seen: set[str] = set()
    for mount, held in by_mount.items():
        if mount in lib.silent:
            continue
        try:
            seen |= held.keys() - _unusable(mount, held).keys()
        except on_disk.DiskSilent:
            lib.silent.add(mount)
    return seen


# --- A show's own folder --------------------------------------------------

# A season's own folder, as Plex names it: "Season 01", "Series 2", "S03", "Specials".
_SEASON_FOLDER = re.compile(r"(?:season|series)[ ._-]*\d+|s\d{1,4}|specials", re.IGNORECASE)
# In the name of a folder made for one episode's download, which is no show's own.
_ONE_EPISODE = re.compile(r"(?<![^\W_])s\d+[ ._-]*e\d+", re.IGNORECASE)
_SEASON_WORDS = (
    "season|series|staffel|saison|temporada|stagione|seizoen|sezon|sezona|säsong|sesong|sæson|kausi"
)


def _folders(path: Sequence[str]) -> str:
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


def _show_key(lib: _Library, seasons: list[PlexSeasonItem]) -> str:
    """Which show it is, the same for one Plex lists under two TMDB ids; one Plex has no id for
    starts with ``?``."""
    first = seasons[0]
    if twin := lib.twins.get(first["show_rating_key"]):
        return twin
    tmdb_id, tvdb_id = first["tmdb_id"], first["tvdb_id"]
    if tvdb_id is None:
        return f"? {first['show_rating_key']}" if tmdb_id is None else f"tmdb {tmdb_id}"
    key = f"tvdb {tvdb_id}" if tmdb_id is None else f"tmdb {tmdb_id}"
    return lib.keys.setdefault((tvdb_id, name_of(first["show_title"])), key)


def _note_folders(
    conn: sqlite3.Connection, lib: _Library, shows: list[tuple[str, list[PlexSeasonItem]]]
) -> None:
    """Count how many files of each show every folder below the root holds, at any depth, and
    note which shows have a folder of their own name inside it. Shows new to the engine with the
    very same files count as one, or neither could tell its folder from the other's."""
    listed = []
    on_record: set[frozenset[str]] = set()
    for title, seasons in shows:
        paths = frozenset(e["path"] for s in seasons for e in s["episodes"] if e["path"])
        first = seasons[0]
        if tracked(conn, "episode", first["tmdb_id"], first["tvdb_id"], [title]) is not None:
            on_record.add(paths)
        listed.append((_show_key(lib, seasons), paths, title, seasons))
    counted: dict[frozenset[str], str] = {}
    # One with an id before one without, whose files are nobody's to the others.
    for show, paths, title, seasons in sorted(listed, key=lambda one: one[0].startswith("?")):
        if paths and paths not in on_record and counted.setdefault(paths, show) != show:
            lib.twins[seasons[0]["show_rating_key"]] = counted[paths]
            continue
        held: Counter[tuple[str, ...]] = Counter()
        for path in paths:
            where = _below_root(lib, path)
            if not isinstance(where, str):
                held[tuple(where[1][:-1])] += 1
        for folders, files in held.items():
            for depth in range(1, len(folders) + 1):
                lib.whose.setdefault(_folders(folders[:depth]), Counter())[show] += files
            named = [
                i
                for i, name in enumerate(folders)
                if _named_after(name, [title]) and not _ONE_EPISODE.search(name)
            ]
            for depth in range(1, max(named, default=0) + 1):
                if not show.startswith("?"):
                    lib.homes.setdefault(_folders(folders[:depth]), set()).add(show)


def _is_own(
    lib: _Library, show: str, titles: list[str], folder: Sequence[str], *, around: bool = False
) -> bool:
    """Whether the folder is the show's own: no other show's files are in it, or it is named
    after this one, holds no other known show's folder and holds more of its files than of
    others Plex knows, which are strays. With *around*, folders of other shows may be in it,
    such as a spin-off's."""
    held = lib.whose.get(_folders(folder), Counter())
    if _named_after(folder[-1], titles):
        inside = lib.homes.get(_folders(folder), set()) - {show}
        if inside and not around:
            return False
        return held[show] > sum(
            n
            for other, n in held.items()
            if other != show and other not in inside and not other.startswith("?")
        )
    return held.keys() <= {show}


def _show_folder(
    lib: _Library, show: str, held: Mapping[str, _Held], titles: Iterable[str]
) -> list[str] | None:
    """The show's own folder below the root, as its parts; None when it cannot be told.

    It is the folder named after the show that holds most of its files, whatever else is there
    and wherever a few of them stray; one that holds another show's folder too only where most
    of its files lie straight in it or in its season folders. With none named so it is the one all its files share,
    where each folder in it holds one season; of a show kept in two folders, the one most files
    are in, told by plainly named season folders.
    """
    titles = list(titles)
    placed = [
        (parts[:-1], season)
        for _, parts, places in held.values()
        for season in {s for s, _, _ in places if s}
    ]
    if not placed:
        return None
    own = partial(_is_own, lib, show, titles)
    episodes = [
        (parts[:-1], (s, n)) for _, parts, places in held.values() for s, n, _ in places if s
    ]
    found = (
        _named_folder(placed, episodes, titles, own)
        or _named_folder(
            [(f[:-1] if f and _is_of_season(f[-1], s) else f, s) for f, s in placed],
            episodes,
            titles,
            partial(own, around=True),
            straight=True,
        )
        or _common_folder(placed, titles, own)
    )
    if found is not None:
        return found
    everything = posixpath.commonpath([_folders(folders) for folders, _ in placed])
    if everything and _named_after(posixpath.basename(everything), titles):
        return None  # the show's folder, but as many files in it are another's
    plain = Counter(tuple(f[:-1] if _SEASON_FOLDER.fullmatch(f[-1]) else f) for f, _ in placed if f)
    most = list(plain.most_common(1)[0][0])
    inside = [(f, s) for f, s in placed if f[: len(most)] == most]
    if not most or any(_is_of_season(most[-1], s) for _, s in inside):
        return None
    return _common_folder(inside, titles, own)


def _named_folder(
    placed: list[tuple[list[str], int]],
    episodes: list[tuple[list[str], tuple[int, int | None]]],
    titles: list[str],
    own: Callable[[Sequence[str]], bool],
    *,
    straight: bool = False,
) -> list[str] | None:
    """The folder of the show's own named after it that holds most of its files, and at least
    half; the deepest of those that hold the same. Not one of a season, nor one of a single
    episode where the show has more. With *straight*, only files right in a folder count."""
    seasons_in: dict[tuple[str, ...], list[int]] = {}
    for folders, season in placed:
        for depth in range(len(folders) if straight else 1, len(folders) + 1):
            seasons_in.setdefault(tuple(folders[:depth]), []).append(season)
    named = [
        folder
        for folder, seasons in seasons_in.items()
        if folder
        and len(seasons) * 2 >= len(placed)
        and _named_after(folder[-1], titles)
        and not _ONE_EPISODE.search(folder[-1])
        and not any(_is_of_season(folder[-1], season) for season in set(seasons))
        and own(folder)
    ]
    held = {f: {e for at, e in episodes if tuple(at[: len(f)]) == f} for f in named}
    several = [folder for folder in named if len(held[folder]) > 1]
    if several:
        return list(max(several, key=lambda folder: (len(seasons_in[folder]), len(folder))))
    # A show of one episode: the outermost, as a folder inside may be that episode's download.
    return (
        list(min(named, key=lambda folder: len(folder)))
        if named and len({e for _, e in episodes}) == 1
        else None
    )


def _common_folder(
    placed: list[tuple[list[str], int]], titles: list[str], own: Callable[[Sequence[str]], bool]
) -> list[str] | None:
    shared_by_all = posixpath.commonpath([_folders(folders) for folders, _ in placed])
    common = shared_by_all.split("/")
    if not shared_by_all or not own(common):
        return None
    seasons = {season for _, season in placed}
    of_season = any(_is_of_season(common[-1], season) for season in seasons) or bool(
        _ONE_EPISODE.search(common[-1])
    )
    if _named_after(common[-1], titles) and not (of_season and len(seasons) == 1):
        return common
    below: dict[str, set[int]] = {}
    for folders, season in placed:
        if len(folders) > len(common):
            below.setdefault(folders[len(common)], set()).add(season)
    if any(
        len(held) > 1 and not any(_is_of_season(folder, s) for s in held)
        for folder, held in below.items()
    ):
        return None
    if len(seasons) > 1 and not of_season:
        # A folder of genres, say, whose folders are each a season of the one show in it.
        return None if below and _all_named(below, titles) else common
    # One season alone, or its folder: the folder shared may be the season's, inside the show's.
    if len(common) == 1:
        return None if of_season else common
    parent = common[:-1]
    if of_season or _named_after(parent[-1], titles):
        return parent if own(parent) else None
    return None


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


def tracked(
    conn: sqlite3.Connection,
    kind: str,
    tmdb_id: int | None,
    tvdb_id: int | None = None,
    names: Iterable[str] = (),
) -> sqlite3.Row | None:
    """The film (*kind* ``"movie"``) or show (``"episode"``) on record under *tmdb_id* or, as
    TMDB lists some shows twice, the show of one of these *names* with the same *tvdb_id*. The
    name counts because TMDB also has the parts of some shows as shows of their own, numbered
    apart, which share one TVDB id."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM {table} WHERE tmdb_id = ?", (tmdb_id,)
    ).fetchone()
    if row is not None or not tvdb_id:
        return row
    known = {name_of(name) for name in names}
    rows = conn.execute("SELECT * FROM engine_series WHERE tvdb_id = ? ORDER BY id", (tvdb_id,))
    return next((r for r in rows if name_of(r["title"]) in known), None)


# --- A tracked title's missing files -------------------------------------

_OPEN_STEPS = state.IMPORT_STEPS[:-1]
_OPEN_STEP = (
    "EXISTS (SELECT 1 FROM engine_import_steps p WHERE p.grab_id = g.id"
    f" AND p.step IN ({', '.join('?' for _ in _OPEN_STEPS)}))"
)


def being_imported(conn: sqlite3.Connection, kind: str, title_id: int) -> bool:
    """Whether a download of the title (*kind* a grab's, ``"movie"`` or ``"tv"``) is being put
    in the library now, or a file it replaced is still to be deleted, so that its folder and its
    files must be left alone."""
    old = (
        "engine_movie_files WHERE movie_id"
        if kind == "movie"
        else "engine_episode_files WHERE series_id"
    )
    row = conn.execute(
        f"SELECT 1 FROM engine_grabs g WHERE g.kind = ?1 AND g.title_id = ?2"
        f" AND (g.state = 'importing' OR {_OPEN_STEP})"
        f" UNION ALL SELECT 1 FROM {old} = ?2 AND replaced_by IS NOT NULL LIMIT 1",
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


#: The downloads stopped: the quality of each, as (name, resolution), by what it was for, a
#: ("movie_id" or "episode_id", id).
Stopped = dict[tuple[str, int], tuple[str, int]]


def stop_downloads(
    conn: sqlite3.Connection,
    now: str,
    *,
    movie_id: int | None = None,
    episode_ids: Iterable[int] = (),
) -> Stopped:
    """Stop the downloads under way for a movie or episodes whose file is in the library
    already. The watcher then takes them out of the download client; what else a season's
    download was for is searched for again. One being imported goes on. No transaction may be
    open, else nothing is stopped."""
    if conn.in_transaction:
        return {}
    grabs: dict[int, Stopped] = {}
    items = [("episode_id", episode) for episode in episode_ids]
    if movie_id is not None:
        items.append(("movie_id", movie_id))
    for column, item in items:
        for grab_id, name, resolution in conn.execute(
            "SELECT g.id, g.quality_name, g.quality_resolution"
            " FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"
            f" WHERE i.{column} = ? AND i.active AND g.state != 'importing' AND NOT {_OPEN_STEP}",
            (item, *_OPEN_STEPS),
        ).fetchall():
            grabs.setdefault(grab_id, {})[column, item] = (name or "", resolution or 0)
    stopped: Stopped = {}
    for grab_id, was_for in sorted(grabs.items()):
        try:
            state.set_grab_state(conn, grab_id, "cancelled", now, error="it is in the library")
        except ValueError:
            logger.info("the download of grab %s moved on, so it is not stopped", grab_id)
        else:
            stopped |= was_for
    return stopped


def worse_than_stopped(conn: sqlite3.Connection, stopped: Stopped) -> str | None:
    """What a person must be told where a download was stopped for a file of a lower resolution
    than it had: only they can say which one they want."""
    worse: list[tuple[str, str]] = []
    for (column, item), (name, resolution) in stopped.items():
        titles, files = (
            ("engine_movies", "engine_movie_files")
            if column == "movie_id"
            else ("engine_episodes", "engine_episode_files")
        )
        row = conn.execute(
            f"SELECT f.quality_name FROM {titles} t JOIN {files} f ON f.id = t.file_id"
            " WHERE t.id = ? AND f.quality_known AND f.quality_resolution < ?",
            (item, resolution),
        ).fetchone()
        if row is not None:
            worse.append((row[0], name))
    if not worse:
        return None
    (here, download), n = worse[0], len(worse)
    what = "the copy that is here is" if n == 1 else f"{n} episodes are here, the first"
    return (
        f"{what} only {here}, and the {download} download under way was stopped for it;"
        " ask for a better copy to have one"
    )


def _want_no_more(
    conn: sqlite3.Connection, now: str, series_id: int, episode_ids: set[int]
) -> set[int]:
    """Want these episodes no more: Plex has them, in a folder that is not their show's.
    Returns those whose download kept starting, and was not stopped."""
    late: set[int] = set()
    if not episode_ids:
        return late
    for _ in range(TRIES):
        stop_downloads(conn, now, episode_ids=sorted(episode_ids))
        with write_transaction(conn):
            still = episode_ids & episodes_lacking_files(conn, series_id)
            store.set_episodes_monitored(conn, still, False)
            late = (episode_ids & episodes_lacking_files(conn, series_id, idle=False)) - still
        if not late:
            break
    return late


def _movie_file(conn: sqlite3.Connection, movie_id: int) -> str | None:
    """Where the tracked movie's file is recorded to be."""
    row = conn.execute("SELECT file_id FROM engine_movies WHERE id = ?", (movie_id,)).fetchone()
    return None if row is None else disks.file_path(conn, "movie", row[0])


def _owe(lib: _Library, title: str) -> None:
    """Leave the title for another reading: a download of it started again each time those
    under way were stopped."""
    why = "a download of it kept starting while Plex was read; Plex is read again for it"
    lib.summary.owed.append(Skipped(title, why))
    lib.summary.late += 1


def _fill_movie(
    conn: sqlite3.Connection,
    lib: _Library,
    row: sqlite3.Row,
    item: Any,
    found: _Found,
    root_id: int,
) -> str | None:
    """Give the tracked movie, which has no file, the one Plex has."""
    path, size, parts = found
    if not size and not movie_lacks_file(conn, row["id"]):
        lib.put_off += 1
        return ALREADY
    for _ in range(TRIES):
        stop_downloads(conn, lib.now, movie_id=row["id"])
        with _atomic(conn):
            if being_imported(conn, "movie", row["id"]) or of_another(
                conn, "movie", [_as_mediaman_sees(lib, path)], row["id"]
            ):
                return ALREADY
            if not movie_lacks_file(conn, row["id"]):
                if not movie_lacks_file(conn, row["id"], idle=False):
                    return ALREADY
                if not size:
                    lib.put_off += 1
                    return ALREADY
                continue  # a download has started since they were stopped
            _place(conn, "engine_movies", row, lib, root_id, _folders(parts[:-1]))
            if lib.settings["monitor_new"] != "all":
                conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (row["id"],))
            store.add_movie_file(
                conn,
                row["id"],
                parts[-1],
                _added(item, lib.now),
                **_file_fields(path, size, "movie"),
            )
        break
    else:
        _owe(lib, row["title"])
    return None


def _place(
    conn: sqlite3.Connection,
    table: str,
    row: sqlite3.Row,
    lib: _Library,
    root_id: int,
    folder: str,
) -> None:
    """Put a tracked title with no file in the folder its files are in. Under a root folder of
    another library than it was to go in, it is of the library there."""
    library = lib.settings["plex_library_id"]
    same = any(r["id"] == row["root_folder_id"] for r in lib.roots)
    kind = "movie" if table == "engine_movies" else "series"
    store.set_title_path(conn, kind, row["id"], root_id, folder)
    conn.execute(
        f"UPDATE {table} SET plex_library_id = CASE WHEN ? THEN COALESCE(plex_library_id, ?)"
        " ELSE ? END WHERE id = ?",
        (same, library, library, row["id"]),
    )


def _root_id(lib: _Library, path: str) -> int:
    """The id of the root folder a held file, at *path* as Plex sees it, is in."""
    root = _root_of(lib, _as_mediaman_sees(lib, path))
    assert root is not None  # only a file below a root folder is held
    return int(root["id"])


def _show_folders(
    lib: _Library, show: str, held: Mapping[str, _Held], titles: Sequence[str]
) -> dict[int, list[str]]:
    """The show's own folder on each disk that has files of it and tells which it is, by root
    folder id."""
    on: dict[int, dict[str, _Held]] = {}
    for path, one in held.items():
        on.setdefault(_root_id(lib, path), {})[path] = one
    found = {root: _show_folder(lib, show, some, titles) for root, some in on.items()}
    return {root: folder for root, folder in found.items() if folder is not None}


def _home_of(lib: _Library, held: Mapping[str, _Held], folders: Mapping[int, list[str]]) -> int:
    """The root folder that holds most of the show's files in its folder there; the library's own
    where two hold as many."""
    count = Counter(
        root
        for path, (_, parts, _) in held.items()
        if (folder := folders.get(root := _root_id(lib, path))) and parts[: len(folder)] == folder
    )
    return max(folders, key=lambda root: (count[root], root == lib.root["id"]))


def folder_of(parts: list[str], folder: list[str]) -> list[str] | None:
    """*folder* as the file at *parts* spells it, where it is in it."""
    own = parts[: len(folder)]
    return own if composed(_folders(own)) == composed(_folders(folder)) else None


def _own_folder(parts: list[str], home: list[str], there: list[str] | None) -> list[str] | None:
    """The show's folder that a file at *parts* is in, as its disk spells it: of the home's name,
    else the one its disk has."""
    return folder_of(parts, home) or (folder_of(parts, there) if there else None)


def _own_place(root_id: int, folder: list[str], home_id: int, home: list[str]) -> dict[str, Any]:
    """The root folder and folder a file is recorded with where they are not its title's: one on
    another disk, or whose disk spells the folder otherwise."""
    if root_id == home_id and folder == home:
        return {}
    return {"root_folder_id": root_id, "folder": None if folder == home else _folders(folder)}


def _fill_series(
    conn: sqlite3.Connection,
    lib: _Library,
    row: sqlite3.Row,
    held: dict[str, _Held],
    outside: list[tuple[int, list[_Place]]],
    folders: Mapping[int, list[str]],
    added: dict[int, str],
) -> str | None:
    """Give the tracked series' episodes that have no file the ones Plex has, where they are
    in the series' own folder; one with no file at all is put in theirs, of *folders*. Episodes
    seen elsewhere, *outside* the root folders too, each with its size, are not wanted: the copy
    there is enough. Nothing is changed of one being downloaded whose file Plex gives no size
    of."""
    series_id, now = row["id"], lib.now
    rows = store.list_episodes(conn, series_id)
    numbered = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
    dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
    empty = all(e["file_id"] is None for e in rows)
    home, home_id = None, 0
    if not empty:
        home_id = row["root_folder_id"]
        if row["path"] and any(r["id"] == home_id for r in lib.roots):
            home = row["path"].split("/")
    elif folders:
        home_id = _home_of(lib, held, folders)
        home = folders[home_id]
    lacking = episodes_lacking_files(conn, series_id, idle=False)
    downloading = lacking - episodes_lacking_files(conn, series_id)
    fits: dict[str, list[int]] = {}
    elsewhere: set[int] = set()
    put_off = 0
    at: dict[str, tuple[int, list[str]]] = {}
    for path, (size, parts, places) in held.items():
        ids = _episodes_at(numbered, dated, places) & lacking
        if not size and ids & downloading:
            lacking -= ids & downloading
            ids -= downloading
            put_off += 1
        root_id = _root_id(lib, path)
        there = folders.get(root_id) if root_id != home_id else None
        if home is None or (folder := _own_folder(parts, home, there)) is None:
            elsewhere |= ids
        elif ids:
            fits[path] = sorted(ids)
            at[path] = root_id, folder
            lacking -= ids
    for size, places in outside:
        ids = _episodes_at(numbered, dated, places)
        elsewhere |= ids if size else ids - downloading
    elsewhere &= lacking
    if being_imported(conn, "tv", series_id):
        return ALREADY
    late = _want_no_more(conn, now, series_id, elsewhere)
    lib.put_off += put_off
    if not fits:
        if not late:
            return ALREADY
        _owe(lib, row["title"])
        return None
    assert home is not None
    for tries_left in reversed(range(TRIES)):
        stop_downloads(conn, now, episode_ids=[i for ids in fits.values() for i in ids])
        with _atomic(conn):
            lacking = episodes_lacking_files(conn, series_id)
            kept = {path: [i for i in ids if i in lacking] for path, ids in fits.items()}
            still = {path: ids for path, ids in kept.items() if ids}
            if being_imported(conn, "tv", series_id):
                return ALREADY
            for path in _of_another_show(conn, lib, still, folders, series_id):
                del still[path]
            # Those of *fits* left out for a download alone.
            met = episodes_lacking_files(conn, series_id, idle=False) - lacking
            missed = [path for path, ids in fits.items() if met.intersection(ids)]
            unsized = sum(not held[path][0] for path in missed)
            if tries_left and len(missed) > unsized:
                continue
            lib.put_off += unsized
            if owed := bool(late) or len(missed) > unsized:
                _owe(lib, row["title"])
            if not still:
                return None if owed else ALREADY
            if empty:
                _place(conn, "engine_series", row, lib, home_id, _folders(home))
            for path, still_lacking in still.items():
                size, parts, places = held[path]
                root_id, folder = at[path]
                record_file(
                    conn,
                    series_id,
                    still_lacking,
                    _folders(parts[len(folder) :]),
                    min((added[s] for s, _, _ in places), default=now),
                    root_id=root_id,
                    **_file_fields(path, size, "tv"),
                    **_own_place(root_id, folder, home_id, home),
                )
            if lib.settings["monitor_new"] != "all":
                kept_ids = [i for ids in still.values() for i in ids]
                store.set_episodes_monitored(conn, kept_ids, False)
        break
    return None


def record_file(
    conn: sqlite3.Connection,
    series_id: int,
    episode_ids: list[int],
    relative_path: str,
    now: str,
    *,
    root_id: int | None = None,
    **fields: Any,
) -> int:
    """Record the file for its episodes; one recorded already, for another episode it holds, is
    linked to these too. With *root_id*, only one in that root folder is the same file. Joins the
    caller's transaction."""
    names = _spellings(store.clean_relative_path(relative_path))
    row = conn.execute(
        "SELECT id FROM engine_episode_files WHERE series_id = ?1"
        " AND relative_path IN (SELECT value FROM json_each(?2))"
        " AND id IN (SELECT file_id FROM engine_episodes WHERE series_id = ?1)"
        " AND (?3 IS NULL OR id IN (SELECT file_id FROM engine_file_places"
        " WHERE kind = 'episode' AND root_folder_id = ?3))",
        (series_id, json.dumps(list(names)), root_id),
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


def _movie(
    conn: sqlite3.Connection, tmdb: TmdbMetadataClient | None, lib: _Library, item: Any
) -> str | None:
    tmdb_id = item["tmdb_id"]
    if tmdb_id is None:
        return "Plex has no TMDB id for it"
    row = tracked(conn, "movie", tmdb_id)
    dropped: list[str] = []
    places: dict[str, _Found] = {}
    for file in item["tracked_files"]:
        path, size = file["path"], file["size"]
        where = _below_root(lib, path)
        if isinstance(where, str):
            dropped.append(f"file {where}")
            lib.not_looked_for[where] += 1
        elif where[0] not in lib.moving:
            places[where[0]] = (path, size, where[1])
    if row is not None and not movie_lacks_file(conn, row["id"], idle=False):
        if _movie_file(conn, row["id"]) in places:
            lib.there += 1
        return ALREADY
    theirs = of_another(conn, "movie", places, None if row is None else row["id"])
    lib.there += len(theirs)
    places = {mine: f for mine, f in places.items() if mine not in theirs}
    if theirs and not places:
        return ALREADY if row is not None else _UNDER_ANOTHER
    wrong = _not_to_take(lib, {mine: size for mine, (_, size, _) in places.items()})
    dropped.extend(f"file {why}" for why in wrong.values())
    found = [(mine, f) for mine, f in places.items() if mine not in wrong]
    if not found:
        reason = _first_reason(dropped, "no file in a folder of its own under the root folder")
        return _Lost(reason) if wrong else reason
    # The largest; of two copies, the one on the library's own disk.
    best, (path, size, parts) = max(found, key=lambda f: (f[1][1], _root_of(lib, f[0]) is lib.root))
    root = _root_of(lib, best)
    assert root is not None
    if row is not None:
        return _fill_movie(conn, lib, row, item, (path, size, parts), root["id"])
    info = None
    if tmdb is not None:
        # Without its details, adopted all the same, the next reading would call it tracked for
        # good; so a TMDB that does not answer leaves it for that one.
        with contextlib.suppress(TmdbNotFoundError):  # Plex's data is worth adopting then
            info = tmdb.movie(tmdb_id)
    with _atomic(conn):
        # Another process may have recorded it while TMDB was asked.
        if of_another(conn, "movie", [best]):
            raise _Unadoptable(_UNDER_ANOTHER)
        movie_id = store.add_movie(
            conn,
            tmdb_id=tmdb_id,
            title=item["title"],
            now=lib.now,
            year=item["year"] or (info.year if info else None),
            imdb_id=info.imdb_id if info else None,
            original_language=info.original_language if info else None,
            plex_library_id=lib.settings["plex_library_id"],
            root_folder_id=root["id"],
            # The folder the file is in: under a library sorted into subfolders, such as
            # Action/Film (2020), the subfolder is not the film's own.
            path=_folders(parts[:-1]),
            monitored=int(lib.settings["monitor_new"] == "all" and not lib.record_only),
        )
        if info is not None:
            store.set_title_runtime(conn, "movie", movie_id, info.runtime_minutes)
            for alt in info.alt_titles:
                store.add_alias(conn, "movie", movie_id, alt.title, alt.source, alt.season_number)
        store.add_movie_file(
            conn, movie_id, parts[-1], _added(item, lib.now), **_file_fields(path, size, "movie")
        )
    return None


def _episode_path(lib: _Library, episode: Any) -> str:
    """The episode's file, as Plex sees it: of versions on several disks, one whose disk is
    there, the library's own first."""
    versions = episode.get("versions") or []
    if len(lib.roots) < 2 or len(versions) < 2:
        return str(episode["path"])

    def rank(path: str) -> tuple[bool, bool, bool, str]:
        mine = _as_mediaman_sees(lib, path)
        root = _root_of(lib, mine)
        away = mine in lib.moving or root is None or root["path"] in lib.away
        return away, root is not lib.root, root is None, path

    return min((str(f["path"]) for version in versions for f in version), key=rank)


def _held_files(
    lib: _Library, seasons: list[PlexSeasonItem]
) -> tuple[dict[str, _Held], dict[str, tuple[str, list[_Place]]], bool]:
    """Each file of the show once, with the (season, episode, air date) it holds and its parts
    below its root; those that cannot be attached at all, with why; and whether any was looked
    for on disk in vain."""
    held: dict[str, _Held] = {}
    loose: dict[str, tuple[str, list[_Place]]] = {}
    mine: dict[str, str] = {}
    for season in seasons:
        sizes = {f["path"]: f["size"] for f in season["tracked_files"]}
        for episode in season["episodes"]:
            path = _episode_path(lib, episode)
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
                if path not in loose:
                    lib.not_looked_for[why] += 1
                loose.setdefault(path, (why, []))[1].append(place)
                continue
            if where[0] in lib.moving:
                continue
            mine[where[0]] = path
            held.setdefault(path, (sizes.get(path, 0), where[1], []))[2].append(place)
    wrong = _not_to_take(lib, {full: held[path][0] for full, path in mine.items() if path in held})
    for full, why in wrong.items():
        loose[mine[full]] = (why, held.pop(mine[full])[2])
    return held, loose, bool(wrong)


def _series(
    conn: sqlite3.Connection,
    tmdb: TmdbMetadataClient | None,
    lib: _Library,
    seasons: list[PlexSeasonItem],
) -> str | None:
    first = seasons[0]
    if all(s["season_number"] == 0 for s in seasons):
        return "Plex has only specials of it"
    tmdb_id, tvdb_id = first["tmdb_id"], first["tvdb_id"]
    if tmdb is not None and tmdb_id is None and tvdb_id is not None:
        tmdb_id = tmdb.find_by_tvdb(tvdb_id)
    row = tracked(conn, "episode", tmdb_id, tvdb_id, [first["show_title"]])
    if row is None and tmdb is None:
        return "no TMDB key is set, so its episodes cannot be listed"
    if row is None and tmdb_id is None:
        return "Plex has no TMDB id for it, and TMDB has none for its TVDB id"
    if row is not None and not episodes_lacking_files(conn, row["id"], idle=False):
        return _whole_series_kept(conn, lib, row, seasons)
    held, loose, lost = _held_files(lib, seasons)
    if not held and (lost or row is None):
        reasons = [f"file {why}" for why, _ in loose.values()]
        if lost:
            return _Lost(_first_reason(reasons, ""))
        return _first_reason(reasons, "no file in a folder of its own under the root folder")
    if row is None:
        assert tmdb is not None
        assert tmdb_id is not None
        info = tmdb.series(tmdb_id)
        plan = plan_refresh(info, "tmdb", series_type=library_type(lib.settings))
        with _atomic(conn):
            names = [first["show_title"], info.title]
            row = tracked(conn, "episode", tmdb_id, tvdb_id or info.tvdb_id, names)
            if row is None:
                _add_series(conn, lib, seasons, tmdb_id, info, plan, held, loose)
                return None
        outcome = _take_into(conn, lib, row, seasons, held, loose)
        # By Plex's name for it nobody could tell that what left the library is back.
        return _LEFT if outcome == ALREADY and _left(conn, row["id"], held) else outcome
    return _take_into(conn, lib, row, seasons, held, loose)


def _left(conn: sqlite3.Connection, series_id: int, held: Mapping[str, _Held]) -> bool:
    """Whether a season these files are of has left the library."""
    gone = conn.execute(
        "SELECT season_number FROM engine_seasons WHERE series_id = ? AND evicted_at IS NOT NULL",
        (series_id,),
    )
    there = {season for _, _, places in held.values() for season, _, _ in places}
    return any(season in there for (season,) in gone)


def _take_into(
    conn: sqlite3.Connection,
    lib: _Library,
    row: sqlite3.Row,
    seasons: list[PlexSeasonItem],
    held: dict[str, _Held],
    loose: Mapping[str, tuple[str, list[_Place]]],
) -> str | None:
    """Give the tracked show what Plex has of it and it lacks, but nothing of another title."""
    names = [seasons[0]["show_title"], row["title"]]
    theirs, folders = _told_apart(conn, lib, seasons, held, names, row["id"])
    there = {
        path: mine
        for path, (why, _) in loose.items()
        if why == _OUTSIDE and (mine := _as_mediaman_sees(lib, path)).startswith("/")
    }
    sizes = {f["path"]: f["size"] for s in seasons for f in s["tracked_files"]}
    seen = _seen_outside(lib, {mine: sizes.get(path, 0) for path, mine in there.items()})
    seen -= of_another(conn, "episode", seen, row["id"])
    outside = [
        (sizes.get(path, 0), places)
        for path, (_, places) in loose.items()
        if there.get(path) in seen
    ]
    own = {path: one for path, one in held.items() if path not in theirs}
    return _fill_series(conn, lib, row, own, outside, folders, _arrivals(lib, seasons))


def _arrivals(lib: _Library, seasons: list[PlexSeasonItem]) -> dict[int, str]:
    """When each season's files came: Plex dates a season, not each episode."""
    return {s["season_number"]: _added(s, lib.now) for s in seasons}


def _told_apart(
    conn: sqlite3.Connection,
    lib: _Library,
    seasons: list[PlexSeasonItem],
    held: Mapping[str, _Held],
    names: Sequence[str],
    series_id: int | None,
) -> tuple[set[str], dict[int, list[str]]]:
    """Which of the files Plex has for a show are another title's, and the show's own folder on
    each disk by the rest of them."""
    show, theirs, rest = _show_key(lib, seasons), set[str](), dict(held)
    while True:
        folders = _show_folders(lib, show, rest, names)
        # Asked again of the rest: without the others, its folder may be another one.
        more = _of_another_show(conn, lib, rest, folders, series_id)
        if not more:
            return theirs, folders
        theirs |= more
        rest = {path: one for path, one in rest.items() if path not in more}


def _add_series(
    conn: sqlite3.Connection,
    lib: _Library,
    seasons: list[PlexSeasonItem],
    tmdb_id: int,
    info: SeriesInfo,
    plan: RefreshPlan,
    held: dict[str, _Held],
    loose: dict[str, tuple[str, list[_Place]]],
) -> None:
    """Record a show new to the engine with the files Plex has that are no other title's. Joins
    the caller's transaction."""
    first, added = seasons[0], _arrivals(lib, seasons)
    names = [first["show_title"], info.title, *(a.title for a in info.alt_titles)]
    theirs, folders = _told_apart(conn, lib, seasons, held, names, None)
    for path in theirs:
        loose[path] = _ANOTHERS, held.pop(path)[2]
    # Some of it is another show's: where the rest is in a folder named as that one's, on whatever
    # disk, it is that show again, under an id nothing ties to it.
    own = {posixpath.join(r["path"], *folder) for r in lib.roots for folder in folders.values()}
    inside = [f"{folder}/_" for folder in own]
    if not held or (theirs and of_another(conn, "episode", inside, own=own)):
        raise _Unadoptable(_UNDER_ANOTHER)
    if not folders:
        raise _Unadoptable(
            "mediaman cannot tell which folder is the show's own, so it is left as it is"
        )
    unattached = [f"file {why}" for why, _ in loose.values()]
    home_id = _home_of(lib, held, folders)
    home = folders[home_id]
    series_id = store.add_series(
        conn,
        tmdb_id=tmdb_id,
        title=info.title,
        now=lib.now,
        series_type=library_type(lib.settings),
        monitor_new="none" if lib.record_only else lib.settings["monitor_new"],
        tvdb_id=info.tvdb_id or first["tvdb_id"],
        imdb_id=info.imdb_id,
        year=info.year or first["year"],
        original_language=info.original_language,
        status=info.status,
        runtime_minutes=plan.runtime_minutes,
        plex_library_id=lib.settings["plex_library_id"],
        root_folder_id=home_id,
        path=_folders(home),
    )
    for alt in info.alt_titles:
        store.add_alias(conn, "series", series_id, alt.title, alt.source, alt.season_number)
    store.refresh_episodes(conn, series_id, plan.episodes, lib.now)
    # So it is refreshed next, which makes it an anime where it is one and its files fit.
    conn.execute("UPDATE engine_series SET last_refreshed_at = NULL WHERE id = ?", (series_id,))
    rows = store.list_episodes(conn, series_id)
    episode_ids = {(e["season_number"], e["episode_number"]): e["id"] for e in rows}
    dated = {e["id"]: d for e in rows if (d := air_day(e["air_date_utc"])) is not None}
    taken: set[int] = set()
    aside: set[int] = set()
    attached = 0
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
        root_id = _root_id(lib, path)
        folder = _own_folder(parts, home, folders.get(root_id) if root_id != home_id else None)
        if folder is None or not ids:
            if not matched and all(season == 0 for season, _, _ in places):
                continue  # nothing shows which of TMDB's specials it is: no reason to give
            if not matched and blocked:
                why = "has air dates that disagree with the episodes TMDB lists"
            elif not matched:
                why = "matches no episode TMDB lists"
            elif folder is None:
                why = "is in a second folder of the show"
                aside.update(matched)
            else:
                why = "another file already holds its episode"
            dropped.append(f"file {why}")
            continue
        taken.update(ids)
        store.add_episode_file(
            conn,
            ids,
            _folders(parts[len(folder) :]),
            when,
            **_file_fields(path, size, "tv"),
            **_own_place(root_id, folder, home_id, home),
        )
        attached += 1
    if not attached:
        raise _Unadoptable(
            _first_reason(unattached + dropped, "none of its files matches an episode TMDB lists")
        )
    # Plex has a file for these; wanting them would fetch what the library already holds.
    store.set_episodes_monitored(conn, aside - taken, False)


def _whole_series_kept(
    conn: sqlite3.Connection, lib: _Library, row: sqlite3.Row, seasons: list[PlexSeasonItem]
) -> str:
    """A show tracked with every file; those Plex has in its folder count as there."""
    folder = store.get_title_path(conn, "series", row["id"])
    paths = [e["path"] for s in seasons for e in s["episodes"] if e["path"]]
    here = [w[0] for path in paths if not isinstance(w := _below_root(lib, path), str)]
    folders = [folder] if folder else []
    if folder and any(r["id"] == row["root_folder_id"] for r in lib.roots):
        folders = [posixpath.join(r["path"], row["path"]) for r in lib.roots]
    lib.there += sum(any(mine.startswith(f + "/") for f in folders) for mine in here)
    return ALREADY
