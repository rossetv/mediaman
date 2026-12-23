"""The move from Sonarr and Radarr into the engine's own library, for the command and the web.

``apply`` reads the apps, finds their folders here and brings the library in, committing in short
steps so mediaman keeps working meanwhile: the configuration, then the titles a few at a time. Each
title goes in with its episodes, its files and its blocklist entries in one transaction, so a
reader of the library, the engine's own included, only ever sees whole titles, and never one
it could search before the releases it must not take are blocked. A title
already adopted is skipped, so a run that stops part-way can simply be run again. The command
tries it first on a temporary copy of the database (``dry_run_copy``).

The API keys are arguments only: never stored, logged or put in an error's text. Both apps
are only ever read with GET. ``progress(phase, done, total)`` is called as the move goes,
sometimes with the database's write lock held, so it must only note the values in memory;
an exception it raises stops the move as any failure does. ``total`` is 0 where a phase has
no count.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mediaman.domain.engine.library import on_disk
from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
from mediaman.domain.engine.metadata.tvmaze import TvmazeClient
from mediaman.domain.engine.migrate import id_map
from mediaman.domain.engine.migrate.adopt_titles import (
    FilesOnDisk,
    adopt_titles,
    find_tmdb_ids,
    missing_root_folders,
    want_left_out,
)
from mediaman.domain.engine.migrate.arr_read import (
    ArrKeyRefused,
    ArrReader,
    ArrReadError,
    ArrUnanswered,
    MovieFilesByMovie,
    PerSeries,
    as_the_app_writes_it,
    slim_file,
    slim_folder,
    slim_movie,
    slim_series,
)
from mediaman.domain.engine.migrate.config import adopt_blocklist, adopt_config
from mediaman.domain.engine.migrate.numbering_check import compare_numbering
from mediaman.domain.engine.migrate.report import MigrationReport, common_cause
from mediaman.domain.engine.migrate.reroot import (
    App,
    RootMap,
    apply_root_map,
    find_folders,
    folders_to_look_at,
    keep_root_map,
)
from mediaman.platform.db import init_db, open_thread_connection, write_transaction
from mediaman.platform.db.connection import SchemaTooOldError, check_schema_version
from mediaman.platform.db.engine_schema import SWITCHED_ON_KEY, EngineSchemaChangedError
from mediaman.shared.arr_move import (
    MOVE_APPLIED,
    MOVE_STARTED,
    _moved_in,
    applying_an_import,
    has_titles_from,
    note_missing_files,
)
from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.time import now_iso

# A batch of titles holds the write lock for at most this many titles or seconds; the
# pause after it is longer than SQLite's longest wait between tries for the lock, so
# mediaman's own writers get in.
BATCH_TITLES = 25
BATCH_SECONDS = 0.5
BATCH_PAUSE_SECONDS = 0.15
_COPY_PREFIX = ".migrate-dry-run-"
# A dry run's copy left by a run that was killed is removed once it is this old.
_STALE_COPY_SECONDS = 3600
# Free space a dry run leaves on the data volume beyond the copy itself.
_COPY_MARGIN_BYTES = 64 * 1024 * 1024

ADDING_TITLES = "Adding titles"
_TITLE_KINDS = ("series", "movie")
# What a title that came lacks of its files, by the kind of title.
_PARTIAL_KINDS = {
    "series": ("files left out", "series files", "series put off"),
    "movie": ("movie files", "films put off", "worse copies"),
}
#: Each kind of app, as a person is told of it: by what it brings.
_APP_LABELS = {"sonarr": "The series app", "radarr": "The films app"}
#: The kind of app that answers with each name.
_APPS_BY_NAME = {"Sonarr": "sonarr", "Radarr": "radarr"}
_UNKNOWN_APP = "mediaman can’t bring a library from what answers at that address."
#: What it says to an app that has nothing but indexers, by the name that one answers with.
_KEEPS_INDEXERS = {
    "Prowlarr": "That app keeps indexers, not films or series. You add your indexers further"
    " down, under Somewhere to search."
}
#: More of a pasted address than this is no part of where an app answers.
_MAX_PATH_PARTS = 5
_NOTHING_CHANGED = "Nothing was changed."
KEPT = "What was adopted before this is kept, each title whole; run it again to adopt the rest."

Progress = Callable[[str, int, int], None]

logger = logging.getLogger(__name__)


def _no_progress(phase: str, done: int, total: int) -> None:
    return None


def no_pause(seconds: float) -> None:
    return None


@dataclass(frozen=True)
class ArrTarget:
    """One app to read: its address and API key. The key is left out of the repr."""

    url: str
    key: str = field(repr=False)


class MigrationError(Exception):
    """The move cannot start or go on; the text says why in plain words, never with a key."""


class ArrUnreachable(MigrationError):
    """An app could not be read: not reached, the key refused, or an answer not understood."""


class NotIdentified(MigrationError):
    """An address given without saying which app it is could not be told: *at* is its place
    among those given, *field* (``url`` or ``key``) what to look at."""

    def __init__(self, message: str, at: int, field: str) -> None:
        super().__init__(message)
        self.at, self.field = at, field


class MissingRootsError(MigrationError):
    """Root folders that titles would go in are not folders this process can see, or hold none
    of the titles' files: *folders*, each with the app that names it so, or None where it goes by
    mediaman's name. ``paths`` are they as the apps write them."""

    def __init__(self, folders: Sequence[tuple[str, App]]) -> None:
        self.folders = list(folders)
        self.paths = list(dict.fromkeys(as_the_app_writes_it(path) for path, _ in folders))
        super().__init__(
            "mediaman cannot see these root folders, or finds none of their titles' files in"
            f" them: {', '.join(self.paths)}. Mount them in mediaman's container at the same"
            " paths, or say what mediaman calls them, then run it again."
            f" {_NOTHING_CHANGED}"
        )


class FilesMissing(MigrationError):
    """So many of the files an app lists are not there that a disk is likely out: the titles
    whose files are came over, but the move does not count as done."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__(
            f"The move is not finished: {'; '.join(missing)}. Bring that disk back, or have the"
            f" app scan its folders again. {KEPT}"
        )


class RefreshRefused(MigrationError):
    """Titles already adopted are refreshed only before the engine is first switched on:
    from then on the engine's library is its own, and the apps' copy of it is out of date."""

    def __init__(self) -> None:
        super().__init__(
            "The engine has been switched on, so its library is no longer refreshed from the"
            f" other apps. {_NOTHING_CHANGED}"
        )


class ArrAddressRefused(MigrationError):
    """An app's address is one Settings would refuse."""


class NoRoomForCopy(MigrationError):
    """The data volume has no room for a dry run's copy of the database."""

    def __init__(self, free_mib: int, needed_mib: int) -> None:
        self.free_mib, self.needed_mib = free_mib, needed_mib
        super().__init__(
            "There is not enough free space beside the database for a dry run's copy of it"
            f" ({free_mib} MiB free, {needed_mib} MiB needed)."
        )


class SchemaTooOld(MigrationError):
    """The database is at a schema this version cannot work on."""


def validate_arr_url(url: str) -> str | None:
    """Why *url* may not be used as the address of an app to read, in plain words, or None.

    The rule Settings apply to those addresses: a LAN or loopback address is allowed, since
    that is where the apps live; another scheme, a user name or password in it, a cloud
    metadata address or a name that does not resolve is not.
    """
    # Imported here: the settings rule lives with the web routes, which the command never loads.
    from mediaman.web.routes.settings.core import _url_refusal

    refusal = _url_refusal("sonarr_url", "This address", url.strip())
    return None if refusal is None else refusal[1]


def _empty_data() -> dict[str, Any]:
    data: dict[str, Any] = {}
    for app in ("sonarr", "radarr"):
        for name in ("series", "movies", "moviefiles", "blocklist", "profiles", "rootfolders"):
            data[f"{app}_{name}"] = []
    data["sonarr_episodes"] = {}
    data["sonarr_episodefiles"] = {}
    return data


def read_arrs(
    sonarr: ArrReader | None, radarr: ArrReader | None, report: MigrationReport
) -> dict[str, Any]:
    """Everything the adopters need, read from whichever apps were given.

    The title lists, the blocklists, the profiles and the root folders are read now, the
    titles and blocklists cut down to the fields the adopters read. A series' episodes and
    files, and a page of movies' files, are read when the adopters reach them and dropped
    after, so a large library never sits in memory whole.

    Raises:
        ArrReadError: an app could not be read.
    """
    data = _empty_data()
    for app, reader in (("sonarr", sonarr), ("radarr", radarr)):
        if reader is None:
            continue
        data[f"{app}_blocklist"] = reader.blocklist()
        data[f"{app}_profiles"] = reader.quality_profiles()
        data[f"{app}_rootfolders"] = [slim_folder(r) for r in reader.root_folders()]
    if sonarr is not None:
        data["sonarr_series"] = [slim_series(s) for s in sonarr.series()]
        data["sonarr_episodes"] = PerSeries(sonarr.episodes)
        data["sonarr_episodefiles"] = PerSeries(
            lambda series_id: [slim_file(f) for f in sonarr.episode_files(series_id)]
        )
    if radarr is not None:
        data["radarr_movies"] = [slim_movie(m) for m in radarr.movies()]
        data["radarr_moviefiles"] = MovieFilesByMovie(radarr, data["radarr_movies"])
    for reader in (sonarr, radarr):
        for line in reader.notes if reader is not None else []:
            report.note(line)
    return data


class _Batches:
    """Called before each title: once the open write holds ``BATCH_TITLES`` titles or has
    held the lock ``BATCH_SECONDS``, commits it, pauses so other writers get in, and opens
    the next."""

    def __init__(self, conn: sqlite3.Connection, pause: Callable[[float], None]) -> None:
        self._conn = conn
        self._pause = pause
        self._held = 0
        self._started = 0.0

    def begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        self._held, self._started = 0, time.monotonic()

    @contextlib.contextmanager
    def idle(self) -> Iterator[None]:
        """Commits the open write, if any, and pauses so other writers get in; opens the next
        when the block ends. Anything slow, such as a read from an arr, belongs in the block."""
        if self._conn.in_transaction:
            self._conn.commit()
            if self._held:
                self._pause(BATCH_PAUSE_SECONDS)
        yield
        self.begin()

    def __call__(self) -> None:
        if self._held >= BATCH_TITLES or time.monotonic() - self._started >= BATCH_SECONDS:
            self._conn.commit()
            self._pause(BATCH_PAUSE_SECONDS)
            self.begin()
        self._held += 1


class _TitleBlocklists:
    """Each title's blocklist entries, written in the title's own transaction once it is in.

    ``follow(index)`` is called before title *index* is adopted and ``write_pending()``
    before any commit, so the entries of the title just adopted go in with it. An entry that
    names no adopted title is left to the last step, ``rest()``, as before.
    """

    def __init__(
        self, conn: sqlite3.Connection, data: Mapping[str, Any], report: MigrationReport, now: str
    ) -> None:
        self._conn, self._data, self._report, self._now = conn, data, report, now
        self._titles = [
            *(("sonarr", "series", t) for t in data.get("sonarr_series") or []),
            *(("radarr", "movie", t) for t in data.get("radarr_movies") or []),
        ]
        self._by_title: dict[tuple[str, Any], list[dict[str, Any]]] = {}
        for app, title_field in (("sonarr", "seriesId"), ("radarr", "movieId")):
            for entry in data.get(f"{app}_blocklist") or []:
                if entry.get(title_field) is not None:
                    self._by_title.setdefault((app, entry[title_field]), []).append(entry)
        self._written: set[int] = set()
        self._pending: int | None = None

    def follow(self, index: int) -> None:
        self.write_pending()
        self._pending = index

    def write_pending(self) -> None:
        if self._pending is None:
            return
        app, kind, title = self._titles[self._pending]
        self._pending = None
        entries = self._by_title.pop((app, title.get("id")), [])
        if not entries or not self._adopted(app, kind, title.get("id")):
            return
        titles_key = "sonarr_series" if app == "sonarr" else "radarr_movies"
        adopt_blocklist(
            self._conn,
            {titles_key: [title], f"{app}_blocklist": entries},
            self._report,
            self._now,
        )
        self._written.update(id(entry) for entry in entries)

    def _adopted(self, app: str, kind: str, arr_id: Any) -> bool:
        engine_id = id_map.engine_id(self._conn, app, kind, arr_id)
        table = "engine_series" if kind == "series" else "engine_movies"
        return (
            engine_id is not None
            and self._conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (engine_id,)).fetchone()
            is not None
        )

    def rest(self) -> dict[str, Any]:
        """*data* with only the blocklist entries not yet written."""
        rest = dict(self._data)
        for app in ("sonarr", "radarr"):
            rest[f"{app}_blocklist"] = [
                e for e in self._data.get(f"{app}_blocklist") or [] if id(e) not in self._written
            ]
        return rest


def run_adopters(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    report: MigrationReport,
    tmdb: TmdbMetadataClient | None = None,
    *,
    refuse_missing_roots: bool = False,
    pause: Callable[[float], None] = no_pause,
    progress: Progress = _no_progress,
    roots_fix: str = "--apply refuses to start until it is.",
    root_map: RootMap | None = None,
    refresh: bool = False,
    disk: FilesOnDisk | None = None,
) -> dict[str, dict[Any, int]]:
    """Run each adopter in order on ``conn``, committing as it goes: the configuration in
    one transaction, then the titles in batches, each with its blocklist entries, then the
    blocklist entries that name no title adopted. TMDB is only asked with no write open. On an error the open transaction is rolled back and what was committed
    before it stays, each title whole. Returns each app's arr profile id -> engine profile id.

    A blocklist entry names a title the engine must already have, so it goes in once its
    title is in, and before the commit that lets the engine see the title.
    *roots_fix* ends the note on a root folder titles use that is not on disk; empty, no root
    folder gets a note, for a caller that lists the root folders itself.

    *root_map* renames the apps' folders, and the engine's root folders already adopted, in
    the configuration's transaction (``reroot``), and is remembered: a later run uses it too,
    given or not, and may add to it. With *refresh*, the titles already adopted
    are made what the apps hold now, each whole, rather than skipped.

    Disks are only looked at with no write open. *disk* is filled in with what was found: a
    file that is not where its app says, or is another, is left out and never wanted for it.

    Raises:
        DiskSilent: a disk stopped answering; what was committed before stays.
        FilesMissing: *refuse_missing_roots* is set and a good share of the files that should
            be in a root folder is not; every title whose files are there was adopted.
        MissingRootsError: *refuse_missing_roots* is set and a root folder titles would go
            in is missing; nothing was written.
        RootMapRefused: *root_map* cannot be used, or changes the one used before; nothing
            was written.
        RefreshRefused: *refresh* is set and the engine has been switched on; nothing was
            written.
        ArrReadError: an app could not be read for a title's episodes or files.
    """
    now = now_iso()
    total = len(data.get("sonarr_series") or []) + len(data.get("radarr_movies") or [])
    disk = disk or FilesOnDisk()
    here, silent = on_disk.folders_and_silent(folders_to_look_at(conn, root_map or [], data))
    disk.roots = here
    try:
        conn.execute("BEGIN IMMEDIATE")
        if refresh and engine_switched_on(conn):
            raise RefreshRefused()
        whole_map, kept_map = keep_root_map(conn, root_map or [])
        # Nothing is known of a folder whose disk is silent: it is not one that is not there.
        if asked := silent & {ours for _, ours, _ in whole_map}:
            raise on_disk.DiskSilent(min(asked))
        for old, new in apply_root_map(conn, whole_map, data, kept_map, here):
            report.note(f"Root folder {old} is now {new}.")
        profiles = adopt_config(conn, data, report, now)
        missing = missing_root_folders(conn, data, here)
        used = [path for path, count in missing.items() if count]
        if asked := silent & set(used):
            raise on_disk.DiskSilent(min(asked))
        if used and refuse_missing_roots:
            raise MissingRootsError([(path, None) for path in used])
        conn.commit()
        for path, count in missing.items() if roots_fix else ():
            titles = "1 title goes" if count == 1 else f"{count} titles go"
            report.note(
                f"Root folder {path}, which {titles} in, is not a folder mediaman"
                f" can see; {roots_fix}"
                if count
                else f"Root folder {path} is not a folder mediaman can see; no title goes in it."
            )
        tmdb_ids = None
        if tmdb is not None:
            progress("Looking up TMDB ids", 0, 0)
            tmdb_ids = find_tmdb_ids(conn, data, tmdb)
        batches = _Batches(conn, pause)
        blocklists = _TitleBlocklists(conn, data, report, now)
        done = 0

        def checkpoint() -> None:
            nonlocal done
            blocklists.follow(done)
            batches()
            progress(ADDING_TITLES, done, total)
            done += 1

        @contextlib.contextmanager
        def idle() -> Iterator[None]:
            blocklists.write_pending()
            with batches.idle():
                yield

        batches.begin()
        adopt_titles(
            conn,
            data,
            report,
            now,
            tmdb_ids=tmdb_ids,
            profiles=profiles,
            checkpoint=checkpoint,
            idle=idle,
            refresh=refresh,
            disk=disk,
        )
        if refresh:
            _note_titles_gone(conn, data, report)
        blocklists.write_pending()
        conn.commit()
        progress(ADDING_TITLES, total, total)
        progress("Adding the blocklist", 0, 0)
        conn.execute("BEGIN IMMEDIATE")
        adopt_blocklist(conn, blocklists.rest(), report, now)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    lines = _missing_files(conn, disk)
    if refuse_missing_roots:
        _note_missing(conn, data, report, disk)
    if lines:
        if refuse_missing_roots:
            raise FilesMissing(lines)
        for line in lines:
            report.note(f"{line}; until they are, the move will not count as finished.")
    if tmdb is None:
        lookups = sum(
            1 for s in data.get("sonarr_series") or [] if not s.get("tmdbId") and s.get("tvdbId")
        )
        if lookups:
            has, them, were = (
                ("has", "it", "it was") if lookups == 1 else ("have", "them", "they were")
            )
            report.note(
                f"{lookups} series in the series app {has} no TMDB id, and no TMDB Read Token is set to"
                f" look {them} up, so {were} skipped."
            )
    return profiles


def _note_missing(
    conn: sqlite3.Connection,
    data: Mapping[str, Any],
    report: MigrationReport,
    disk: FilesOnDisk,
) -> None:
    """Remember how many of each app's files were left out, for another run to bring them."""
    kinds = dict(conn.execute("SELECT path, kind FROM engine_root_folders").fetchall())
    missing = {
        app: sum(n for path, n in disk.lost.items() if (kinds.get(path) == "movie") == movies)
        + report.count(put_off, "unresolved")
        for app, key, movies, put_off in (
            ("sonarr", "sonarr_series", False, "series put off"),
            ("radarr", "radarr_movies", True, "films put off"),
        )
        if data.get(key)
    }
    with write_transaction(conn):
        note_missing_files(conn, missing)


def _files_there(conn: sqlite3.Connection, root: sqlite3.Row, disk: FilesOnDisk) -> int:
    """How many files are in the root folder: those the library has there, each seen when it was
    recorded, or found by this run where that is more."""
    files = (
        "engine_movies t JOIN engine_movie_files f ON f.id = t.file_id"
        if root["kind"] == "movie"
        else "engine_series t JOIN engine_episode_files f ON f.series_id = t.id"
    )
    (recorded,) = conn.execute(
        f"SELECT COUNT(*) FROM {files} WHERE t.root_folder_id = ?", (root["id"],)
    ).fetchone()
    return max(int(recorded), disk.found[root["path"]])


def _missing_files(conn: sqlite3.Connection, disk: FilesOnDisk) -> list[str]:
    """In words, each root folder so many of whose files are missing that a disk may be out."""
    lines = []
    for root in conn.execute("SELECT id, path, kind FROM engine_root_folders ORDER BY path"):
        path = root["path"]
        lost, there = disk.lost[path], _files_there(conn, root, disk)
        if on_disk.too_many_missing(lost, there):
            app = _APP_LABELS["radarr" if root["kind"] == "movie" else "sonarr"]
            lists = f"{app.lower()} lists in {path}"
            if lost + there == 1:
                what = f"the one file {lists} is not"
            elif there == 0:
                what = f"none of the {lost} files {lists} is"
            else:
                what = f"{lost} of the {lost + there} files {lists} are not"
            lines.append(f"{what} there as it says (the first {disk.first_lost[path]})")
    return lines


def apps_moved(conn: sqlite3.Connection, apps: Sequence[str], data: Mapping[str, Any]) -> list[str]:
    """Those of *apps* whose library a finished run brought in: not one that lists titles of
    which none came, for whatever reason, as mediaman must still delete nothing of it."""
    titles = {"sonarr": "sonarr_series", "radarr": "radarr_movies"}
    return [app for app in apps if not data.get(titles[app]) or has_titles_from(conn, app)]


def engine_switched_on(conn: sqlite3.Connection) -> bool:
    """Whether the engine has ever run switched on, downloading and importing for itself."""
    return (
        conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (SWITCHED_ON_KEY,)).fetchone()
        is not None
    )


def _note_titles_gone(
    conn: sqlite3.Connection, data: Mapping[str, Any], report: MigrationReport
) -> None:
    """Note the titles adopted earlier that an app read no longer lists: they are left as
    they are, for a person to look at. An app with no titles read is taken as not read."""
    for app, kind, key, table in (
        ("sonarr", "series", "sonarr_series", "engine_series"),
        ("radarr", "movie", "radarr_movies", "engine_movies"),
    ):
        listed = {t.get("id") for t in data.get(key) or []}
        if not listed:
            continue
        gone = sum(
            1
            for (arr_id,) in conn.execute(
                f"SELECT m.arr_id FROM arr_id_map m JOIN {table} t ON t.id = m.engine_id"
                " WHERE m.service = ? AND m.arr_kind = ?",
                (app, kind),
            )
            if arr_id not in listed
        )
        if gone:
            name = _APP_LABELS[app].lower()
            titles = kind if gone == 1 else ("series" if kind == "series" else "movies")
            report.note(
                f"{gone} {titles} adopted earlier {'is' if gone == 1 else 'are'} no longer in"
                f" {name}; left as {'it is' if gone == 1 else 'they are'}."
            )


def tmdb_client(conn: sqlite3.Connection, secret_key: str) -> TmdbMetadataClient | None:
    """A TMDB client on the saved Read Token, or None when none is saved."""
    token = get_string_setting(conn, "tmdb_read_token", secret_key=secret_key, default="")
    return TmdbMetadataClient(token.strip()) if token.strip() else None


def compare_numbering_safely(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    report: MigrationReport,
    tmdb: TmdbMetadataClient | None,
) -> None:
    """Compare the numbering on *conn* with TMDB and TVmaze, noting a failure on *report*."""
    try:
        compare_numbering(conn, data, report, tmdb, TvmazeClient() if tmdb else None)
    except Exception as exc:  # rationale: the comparison only informs; it must not stop the run
        report.note(f"Numbering could not be compared ({type(exc).__name__}).")


def _remove_copy(path: str) -> None:
    for name in (path, f"{path}-wal", f"{path}-shm", f"{path}-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def _remove_stale_copies(directory: Path) -> None:
    """Remove the copies a killed dry run left: those, with their -wal and -shm, that nothing
    has written to for an hour."""
    newest: dict[str, float] = {}
    for entry in directory.glob(f"{_COPY_PREFIX}*"):
        base = entry.name.removesuffix("-journal").removesuffix("-wal").removesuffix("-shm")
        with contextlib.suppress(OSError):
            newest[base] = max(newest.get(base, 0.0), entry.stat().st_mtime)
    for base, modified in newest.items():
        if time.time() - modified >= _STALE_COPY_SECONDS:
            _remove_copy(str(directory / base))


def remove_stale_dry_run_copies(conn: sqlite3.Connection) -> None:
    """Remove the stale dry-run copies beside the database *conn* is open on: a copy holds the
    whole database, sealed settings included, so one a killed run left should not stay."""
    main = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    if main:
        _remove_stale_copies(Path(main).parent)


def _refuse_without_room_for_copy(db_path: Path) -> None:
    size = sum(p.stat().st_size for p in (db_path, Path(f"{db_path}-wal")) if p.exists())
    free = shutil.disk_usage(db_path.parent).free
    if free < size + _COPY_MARGIN_BYTES:
        raise NoRoomForCopy(free // 2**20, (size + _COPY_MARGIN_BYTES) // 2**20)


@contextlib.contextmanager
def dry_run_copy(db_path: Path, *, upgrade: bool) -> Iterator[sqlite3.Connection]:
    """The database copied to a temporary file beside it, removed when the block ends,
    whatever happens; the real file is never written. The copy is a file, not memory: a
    large database would otherwise sit in the process's heap, and it sits on the data's own
    volume: the system's temporary folder can be a small memory disk.

    *upgrade* brings the copy's schema up to date, for a process that has not done so for
    the real file. A running app has, and must not: that would point its own connections
    at the copy.

    Raises:
        SchemaTooOld: the database is at a schema this version cannot work on.
        NoRoomForCopy: the volume has no room for the copy.
        sqlite3.Error: the database could not be read.
    """
    try:
        check_schema_version(str(db_path))
    except (SchemaTooOldError, EngineSchemaChangedError) as exc:
        raise SchemaTooOld(str(exc)) from exc
    _remove_stale_copies(db_path.parent)
    _refuse_without_room_for_copy(db_path)
    with tempfile.NamedTemporaryFile(
        dir=db_path.parent, prefix=_COPY_PREFIX, suffix=".db", delete=False
    ) as scratch:
        work = scratch.name
    try:
        source = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            copy = sqlite3.connect(work)
            try:
                source.backup(copy)
            finally:
                copy.close()
        finally:
            source.close()
        conn = init_db(work) if upgrade else open_thread_connection(work)
    except BaseException:
        _remove_copy(work)
        raise
    try:
        yield conn
    finally:
        conn.close()
        _remove_copy(work)


class _SummaryReport(MigrationReport):
    """The report, also keeping why each title that did not come was left."""

    def __init__(self) -> None:
        super().__init__()
        self.left: list[str] = []

    def unresolved(self, kind: str, line: str, *, left_out: bool = False) -> None:
        super().unresolved(kind, line, left_out=left_out)
        if kind in _TITLE_KINDS:
            self.left.append(line)


class _Resent:
    """*progress*, keeping its last call so it can be made again before each request to an
    app: a progress that raises to stop the run then stops it there too, between tries."""

    def __init__(self, progress: Progress) -> None:
        self._progress = progress
        self._last: tuple[str, int, int] = ("", 0, 0)

    def __call__(self, phase: str, done: int, total: int) -> None:
        self._last = (phase, done, total)
        self._progress(phase, done, total)

    def again(self) -> None:
        self._progress(*self._last)


def _where_it_answers(target: ArrTarget, check: Callable[[], None]) -> tuple[str, str]:
    """The name of the app at an address, and the address it answers at: as typed or, where a
    page of the app was copied, the part of it that leads to the app."""
    parts = urlsplit(target.url.strip())
    path = [part for part in parts.path.split("/") if part][:_MAX_PATH_PARTS]
    refused: ArrReadError | None = None
    for n in range(len(path), -1, -1):
        url = urlunsplit((parts.scheme, parts.netloc, "/".join(["", *path[:n]]), "", ""))
        try:
            return ArrReader("The app", url, target.key.strip(), check=check).app_name(), url
        except ArrUnanswered:
            raise
        except ArrReadError as exc:
            # A key refused anywhere on the way says more than a page that is not there.
            refused = refused if isinstance(refused, ArrKeyRefused) else exc
    assert refused is not None
    raise refused


def _unanswered(exc: ArrUnanswered) -> str:
    if "HTTP" in str(exc):
        return "What is at that address answered with an error. Check that the app is running."
    if "in time" in str(exc):
        return "Nothing answered at that address in time. Try again, or check it."
    return "Nothing answered at that address. Check it."


def identify(
    targets: Sequence[ArrTarget], check: Callable[[], None]
) -> tuple[ArrTarget | None, ArrTarget | None]:
    """Which of *targets* holds the series and which the films, as each app says of itself:
    ``(series, films)``, either None where none of them does.

    Raises:
        NotIdentified: one did not answer, refused its key, or is no app a library can be
            brought from.
    """
    found: dict[str, ArrTarget] = {}
    for at, target in enumerate(targets):
        try:
            name, url = _where_it_answers(target, check)
        except ArrKeyRefused as exc:
            raise NotIdentified("That key was refused. Copy it again.", at, "key") from exc
        except ArrUnanswered as exc:
            raise NotIdentified(_unanswered(exc), at, "url") from exc
        except ArrReadError as exc:
            redirected = "redirected" in str(exc)
            message = f"{exc}." if redirected else _UNKNOWN_APP
            raise NotIdentified(message, at, "url") from exc
        app = _APPS_BY_NAME.get(name)
        if app is None:
            raise NotIdentified(_KEEPS_INDEXERS.get(name, _UNKNOWN_APP), at, "url")
        if app in found:
            brings = "series" if app == "sonarr" else "films"
            raise NotIdentified(f"Both addresses give your {brings}. Enter it once.", at, "url")
        found[app] = replace(target, url=url)
    return found.get("sonarr"), found.get("radarr")


def _readers(
    sonarr: ArrTarget | None, radarr: ArrTarget | None, check: Callable[[], None]
) -> list[ArrReader | None]:
    targets = ((_APP_LABELS["sonarr"], sonarr), (_APP_LABELS["radarr"], radarr))
    for label, target in targets:
        why = None if target is None else validate_arr_url(target.url)
        if why:
            raise ArrAddressRefused(f"{label}'s address cannot be used: {why} {_NOTHING_CHANGED}")
    try:
        return [
            None
            if target is None
            else ArrReader(label, target.url.strip(), target.key.strip(), check=check)
            for label, target in targets
        ]
    except ArrReadError as exc:
        raise ArrUnreachable(f"{exc}. {_NOTHING_CHANGED}") from exc


def _read(
    sonarr: ArrTarget | None,
    radarr: ArrTarget | None,
    report: MigrationReport,
    progress: _Resent,
) -> dict[str, Any]:
    names = " and ".join(n for n, t in (("series", sonarr), ("films", radarr)) if t is not None)
    if not names:
        raise MigrationError("Give the address of an app to read.")
    son, rad = _readers(sonarr, radarr, progress.again)
    progress(f"Reading your {names}", 0, 0)
    try:
        return read_arrs(son, rad, report)
    except ArrReadError as exc:
        raise ArrUnreachable(f"{exc}. {_NOTHING_CHANGED}") from exc


def _incomplete(report: MigrationReport) -> dict[str, int]:
    """How many titles of each kind came without some of their files."""
    return {
        kind: sum(report.count(sort, "unresolved") for sort in sorts)
        for kind, sorts in _PARTIAL_KINDS.items()
    }


def _to_audit(report: _SummaryReport) -> dict[str, Any]:
    """What the audit entry of a move says of it, for the page to tell after a restart."""
    return {
        **report.totals(),
        "why": common_cause(report.left),
        "incomplete": _incomplete(report),
    }


def _summary(conn: sqlite3.Connection, report: _SummaryReport) -> dict[str, Any]:
    """What the library holds from the apps now, as the setup page shows it."""
    # Aired, monitored and without a file: what the engine would search for first.
    wanted_episodes = conn.execute(
        "SELECT COUNT(*) FROM engine_episodes e"
        " JOIN arr_id_map m ON m.service = 'sonarr' AND m.arr_kind = 'series'"
        " AND m.engine_id = e.series_id"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id"
        " AND n.season_number = e.season_number"
        " WHERE e.file_id IS NULL AND e.monitored = 1 AND s.monitored = 1"
        " AND n.monitored = 1 AND n.evicted_at IS NULL AND e.air_date_utc <= ?",
        (now_iso(),),
    ).fetchone()[0]
    wanted_movies = conn.execute(
        "SELECT COUNT(*) FROM engine_movies t JOIN arr_id_map m ON m.service = 'radarr'"
        " AND m.arr_kind = 'movie' AND m.engine_id = t.id"
        " WHERE t.file_id IS NULL AND t.monitored = 1 AND t.evicted_at IS NULL"
    ).fetchone()[0]
    adopted_or_kept = {
        kind: report.count(kind, "adopted") + report.count(kind, "skipped") for kind in _TITLE_KINDS
    }
    return {
        "series": adopted_or_kept["series"],
        "movies": adopted_or_kept["movie"],
        "wanted": wanted_episodes + wanted_movies,
        "skipped_total": len(report.left),
        "skipped_why": common_cause(report.left),
        "partial_total": sum(_incomplete(report).values()),
    }


def _silent(exc: on_disk.DiskSilent) -> str:
    text = str(exc)
    return (
        f"{text[0].upper()}{text[1:]}. It may still be waking up: try again, and check that disk"
        " if it stays silent."
    )


def note_move_start(conn: sqlite3.Connection, actor: str, apps: Sequence[str]) -> None:
    """Write that an import of *apps* starts, for those not moved in yet: one a restart cuts
    off then counts as no move (``shared.arr_move``)."""
    first = [app for app in apps if not _moved_in(conn, app)]
    if not first:
        return
    with write_transaction(conn):
        security_event_or_raise(conn, event=MOVE_STARTED, actor=actor, detail={"apps": first})


def _audit_failed_move(
    conn: sqlite3.Connection, actor: str, report: _SummaryReport, apps: list[str]
) -> None:
    """Record a move that stopped part-way, with what it had done; never hides the failure."""
    try:
        with write_transaction(conn):
            security_event_or_raise(
                conn,
                event=MOVE_APPLIED,
                actor=actor,
                detail={**_to_audit(report), "apps": apps, "failed": True},
            )
    except Exception:  # rationale: the move's own failure is what the caller must see
        logger.exception("The audit entry for a move that stopped part-way could not be written")


@applying_an_import()
def apply(
    conn: sqlite3.Connection,
    secret_key: str,
    sonarr: ArrTarget | None,
    radarr: ArrTarget | None,
    progress: Progress,
    *,
    actor: str = "setup",
    root_map: RootMap | None = None,
    begin: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Copy the apps' library into the engine on *conn*, a connection of this thread's own,
    and write an audit entry for it as *actor*. *begin* is called once all is read and every
    folder of theirs is found here, before the first write; it may raise to stop.

    It may run with the engine on: each title is committed whole, with its blocklist entries,
    so the engine never sees half a title, nor one whose refused releases are not yet blocked.

    *root_map* is as ``run_adopters`` takes it; a folder not in it is looked for here
    (``find_folders``).

    Raises:
        ArrUnreachable: an app could not be read; the text says what was kept.
        FilesMissing: too many files are not on disk; what was found there is kept.
        MissingRootsError: folders of the apps', named as they name them, are nowhere here;
            nothing was changed.
        RootMapRefused: nothing was changed.
    """
    progress = resent = _Resent(progress)
    report, disk = _SummaryReport(), FilesOnDisk(check=resent.again)
    data = _read(sonarr, radarr, report, resent)
    apps = [app for app, target in (("sonarr", sonarr), ("radarr", radarr)) if target]
    progress("Finding your files", 0, 0)
    try:
        root_map, lost = find_folders(conn, data, root_map or [])
    except ArrReadError as exc:
        raise ArrUnreachable(f"{exc}. {_NOTHING_CHANGED}") from exc
    except on_disk.DiskSilent as exc:
        raise MigrationError(f"{_silent(exc)} {_NOTHING_CHANGED}") from exc
    if lost:
        raise MissingRootsError(lost)
    begin()
    note_move_start(conn, actor, apps)
    try:
        run_adopters(
            conn,
            data,
            report,
            tmdb_client(conn, secret_key),
            refuse_missing_roots=True,
            pause=time.sleep,
            progress=progress,
            roots_fix="",
            root_map=root_map,
            disk=disk,
        )
    except Exception as exc:
        _audit_failed_move(conn, actor, report, apps)
        if isinstance(exc, ArrReadError):
            raise ArrUnreachable(f"{exc}. {KEPT}") from exc
        if isinstance(exc, on_disk.DiskSilent):
            raise MigrationError(f"{_silent(exc)} {KEPT}") from exc
        raise
    with write_transaction(conn):
        security_event_or_raise(
            conn,
            event=MOVE_APPLIED,
            actor=actor,
            detail={**_to_audit(report), "apps": apps_moved(conn, apps, data)},
        )
        # Only episodes are noted: an import of films alone says nothing about their disks.
        if "sonarr" in apps:
            want_left_out(conn)
    return _summary(conn, report)
