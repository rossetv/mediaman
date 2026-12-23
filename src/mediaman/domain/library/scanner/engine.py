"""Scan engine — orchestrates a full Plex library scan.

For each configured library the engine:

1. Fetches all items from Plex (via scanner.fetch).
2. Upserts each item into ``media_items`` (via phases.upsert) and advances
   its last-watched date.
3. Lets every key of a kept title have what its keep means.
4. Prunes rows Plex no longer lists, reads people's plays, refreshes the
   picks and sends the newsletter.

The scan never schedules or removes a title: that is done by eviction,
when a disk needs room. The SQL, Plex I/O and date caching each live in
their own module; this module is orchestration only.

Import-cycle rule: repository imports nothing from fetch; fetch may import
repository; this module orchestrates both.
"""

# rationale: scan orchestrator — owns the per-library commit boundary so a
# SIGKILL mid-scan can only roll back the in-flight library, never a successful
# upsert from an earlier one. The per-library scan body lives in
# _scan_library so this shell stays scannable; the helpers there do not
# commit, leaving the transaction boundary visible in run_scan.

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from datetime import timedelta
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

import requests
from plexapi.exceptions import PlexApiException

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient
    from mediaman.domain.library.scanner.runner import ScanSummary

from mediaman.domain.ai.picks.enrich import (
    drop_adult_picks as _drop_adult_picks,
)
from mediaman.domain.ai.picks.persist import (
    prune_old_picks as _prune_old_picks,
)
from mediaman.domain.ai.picks.personal import (
    refresh_people as _refresh_people,
)
from mediaman.domain.ai.picks.taste_portrait import (
    refresh_portraits as _refresh_portraits,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library.plex_folders import Decisions
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata._plex_types import PlexMovieItem, PlexSeasonItem
from mediaman.domain.library.plex_link.sync import read_plays as _read_plays
from mediaman.domain.library.scanner import repository
from mediaman.domain.library.scanner._placing import placed_item, settle
from mediaman.domain.library.scanner._scan_library import (
    begin_write,
    item_savepoint,
    scan_movie_library,
    scan_tv_library,
    settle_watches,
)
from mediaman.domain.library.scanner._sync_library import (
    LibraryRead,
    next_mark,
    read_library,
    read_marks,
    store_library,
    write_marks,
)
from mediaman.domain.library.scanner.fetch import PlexFetcher, PlexItemFetch
from mediaman.domain.library.scanner.import_dates import ImportDates
from mediaman.domain.library.scanner.phases.delete import remove_orphans
from mediaman.domain.library.scanner.phases.upsert import upsert_item as _phase_upsert_item
from mediaman.domain.library.scanner.repository.rekeyed import title_files
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_gone_library_ids
from mediaman.domain.mail.newsletter import NewsletterConfigError
from mediaman.domain.mail.newsletter import send_newsletter as _send_newsletter
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.settings_reader import get_bool_setting as _get_bool_setting
from mediaman.shared.settings_reader import get_setting as _get_setting
from mediaman.shared.time import now_iso, now_utc
from mediaman.shared.time import parse_iso_utc as _parse_iso_utc

logger = logging.getLogger(__name__)

# What reading a library from Plex may raise.
_FETCH_ERRORS = (
    PlexApiException,
    requests.RequestException,
    SafeHTTPError,
    ParseError,
    ValueError,
)

__all__ = ["ScanEngine"]

# Settings key holding when each library with items that Plex no longer lists was first found gone.
_GONE_LIBRARIES_KEY = "gone_libraries"
# How long after it was first found gone a run must begin to confirm it: every run in a short
# spell may ask a Plex that has just started and does not list all its libraries yet.
_GONE_FOR = timedelta(hours=1)
# Off: what it would do to the file of a kept copy is not yet certain.
_PRUNE_GONE_LIBRARIES = False

_gone_reads: DiskReads[bool] = DiskReads(8)

# The last library sync's counts; a sync every minute that finds the same says so at DEBUG.
_last_sync_summary: dict[str, int] | None = None


def _coerce_lib_ids(raw: Iterable[str]) -> set[int]:
    """Coerce an iterable of library ID strings to a set of ints.

    Raises:
        ValueError: If any entry cannot be coerced to an integer.  A
            malformed library ID (e.g. ``"all"``, an empty string) is a
            configuration error that would produce a silently-incomplete
            scan; surfacing it as an exception at the boundary is
            preferable to a warning that may go unnoticed.
    """
    result: set[int] = set()
    for lib_id in raw:
        try:
            result.add(int(lib_id))
        except (ValueError, TypeError):
            raise ValueError(f"malformed library id: {lib_id!r}") from None
    return result


# True of an entry of a title mediaman removed.
_REMOVED = "a.action IN ('deleted', 'evicted')"
# When the title of the entry, as stored, came: a file fetched again has a newer date.
_STORED_SINCE = "(SELECT added_at FROM media_items mi WHERE mi.id = a.media_item_id) AS added_at"


def _is_older(added_at: str | None, removed_at: str) -> bool:
    """Whether what is stored was there before the removal; so is what is not stored."""
    added, removed = _parse_iso_utc(added_at), _parse_iso_utc(removed_at)
    return added is None or removed is None or added < removed


def _is_gone(path: str, library: str) -> bool:
    """Whether the disk shows that there is no file at *path*: the folder of its *library* is
    there and holds something besides the title's own, which a removal may leave empty. A bare
    one may be the mount point of a disk that is away. Raises where the disk does not answer."""
    if os.path.lexists(path):
        return False
    own = os.path.relpath(path, library).split(os.sep)[0]
    return own != os.pardir and any(name != own for name in os.listdir(library))


def _files_of(item: PlexMovieItem | PlexSeasonItem) -> set[str]:
    return {str(entry["path"]) for entry in item.get("tracked_files") or ()}


class ScanEngine:
    """Orchestrates a full library scan across one or more Plex library sections.

    Args:
        conn: Open SQLite connection (with row_factory set to sqlite3.Row).
        plex_client: Object providing ``get_movie_items``, ``get_show_seasons``,
            ``get_watch_history``, and ``get_season_watch_history``.
        library_ids: Ordered list of Plex section IDs to scan.
        library_types: Mapping of library_id -> its type, for every library Plex
            lists, scanned or not. A library it lacks is gone from Plex, unless
            it is empty.
        library_titles: Mapping of library_id -> library title (e.g. ``"Anime"``).
        library_uuids: Mapping of library_id -> what tells it from a library made
            again under the same id; the sync reads one whose value changed in full.
        secret_key: Application secret, for decrypting what the follow-ups read.
    """

    def __init__(
        self,
        *,
        conn: sqlite3.Connection,
        plex_client: PlexClient,
        library_ids: list[str],
        library_types: dict[str, str],
        library_titles: dict[str, str] | None = None,
        library_uuids: dict[str, str] | None = None,
        secret_key: str,
    ) -> None:
        self._conn = conn
        self._plex = plex_client
        self._library_ids = library_ids
        self._library_types = library_types
        self._library_titles = {
            lib_id: title.lower() for lib_id, title in (library_titles or {}).items()
        }
        self._library_uuids = library_uuids or {}
        self._secret_key = secret_key
        # When the current run began, before it listed anything in Plex.
        self._started_at: str | None = None
        self._full_walk = False
        # The keys Plex lists in the current run, as far as it has been read.
        self._listed_keys: set[str] = set()
        # Why each library the current run could not read from Plex was left out of it.
        self._left_out: dict[str, str] = {}
        # The path and season of each title whose watch history the current run could not read.
        self._unread_places: set[tuple[object, object]] = set()

        # How the paths Plex gives in each library are mapped in the current run.
        self._decisions: Decisions = {}

        self._fetcher = PlexFetcher(
            plex_client=plex_client,
            library_types=library_types,
            library_titles=self._library_titles,
        )
        self._import_dates = ImportDates()

    def sync_library(self, *, full: bool = False) -> dict[str, int]:
        """Sync media items from Plex without the weekly scan's follow-ups.

        A lightweight alternative to run_scan that brings the ``media_items``
        table to what Plex holds now. No newsletter, no picks.

        Each library is read in full once a week, and otherwise only for what
        changed since the last sync of it that ended well; what Plex lists now
        comes from a listing of keys, so a title gone from Plex is removed at
        once, as an orphan. Titles are read and stored a page at a time, each
        page committed before the next is read, so no SQLite write lock is held
        while Plex is waited on and what the sync holds does not grow with the
        library. See _sync_library. With *full* every library is read whole, as a person's
        press of the button asks.
        """
        self._full_walk = full
        self._started_at = now_iso()
        self._listed_keys = set()
        self._unread_places = set()
        self._left_out = {}
        summary = {"synced": 0, "errors": 0, "removed": 0}
        try:
            self._sync_libraries(summary)
            self._record_unread_history()
        except BaseException:
            self._roll_back_failed_run()
            raise
        finally:
            # Libraries committed before a failure are already in the DB.
            watch_catalog.clear_library_index()
        global _last_sync_summary
        quiet = summary == _last_sync_summary and not summary["errors"]
        _last_sync_summary = summary
        logger.log(
            logging.DEBUG if quiet else logging.INFO,
            "Library sync complete: %d synced, %d orphans removed, %d errors",
            summary["synced"],
            summary["removed"],
            summary["errors"],
        )
        return summary

    @property
    def left_out(self) -> Mapping[str, str]:
        """Why each library the last run could not read from Plex was left out, by its id."""
        return self._left_out

    def _place_paths(self) -> None:
        """Learn how the paths Plex gives are mapped, and move the stored ones along.

        Once that changed, the next sync reads every library whole: a title that could not be
        placed before may be now, and the other way round.
        """
        types = {key: self._library_types.get(key, "") for key in self._library_ids}
        settled = settle(self._conn, begin_write, self._plex, types)
        self._decisions = settled.decisions
        if settled.changed:
            begin_write(self._conn)
            write_marks(self._conn, {})
        self._conn.commit()

    def placed[Item: (PlexMovieItem, PlexSeasonItem)](self, library_id: str, item: Item) -> Item:
        """*item*, as Plex lists it in the library, with its paths where mediaman has the files."""
        decision = self._decisions.get(library_id)
        if decision is None or not decision.rules:
            return item
        return placed_item(PathMapper(decision.rules), item)

    def _roll_back_failed_run(self) -> None:
        """Drop the half-written library a failed sync phase leaves open on the connection.

        Callers that do not roll back (the manual scan, the sync route) would
        otherwise commit it with their next write. Each library is committed
        as it goes, so only the in-flight one is lost. A failing rollback is
        logged: it must not hide the error being raised.
        """
        try:
            if self._conn.in_transaction:
                self._conn.rollback()
        except sqlite3.Error:
            logger.exception("Rollback after a failed scan or library sync failed")

    def _sync_libraries(self, summary: dict[str, int]) -> None:
        """Read what every library lists, then store each a page at a time and drop its orphans.

        A library of unknown or unsupported type is left out: what it holds would
        be stored as films, and what it held pruned. One Plex fails to answer for
        is logged and counted in ``summary["errors"]``, and nothing of it is pruned;
        the others still sync. A library's mark moves on only once it is stored
        and Plex gave its watch history.
        """
        self._place_paths()
        marks = read_marks(self._conn)
        reads: dict[str, LibraryRead] = {}
        for lib_id in self._library_ids:
            if (reason := self._unreadable(lib_id)) is not None:
                self._leave_out(lib_id, reason, summary)
                continue
            try:
                reads[lib_id] = read_library(self, lib_id, marks.get(lib_id))
            except (*_FETCH_ERRORS, sqlite3.Error):
                # skip-one-bad-library — a fetch failure must not abort other libraries
                logger.exception("Library sync failed for library %s", lib_id)
                self._leave_out(lib_id, "Plex failed to answer for it", summary)
        for read in reads.values():
            self._listed_keys.update(read.listed)
        self._import_dates.ensure_loaded()
        begin_write(self._conn)
        repository.carry_stranded_keeps(self._conn)
        self._conn.commit()
        new_marks = {lib_id: marks[lib_id] for lib_id in self._library_ids if lib_id in marks}
        for lib_id, read in reads.items():
            try:
                failed = store_library(self, read, summary)
            except _FETCH_ERRORS:
                logger.exception("Library sync failed for library %s", lib_id)
                self._roll_back_failed_run()
                self._leave_out(lib_id, "Plex failed to answer for it", summary)
                continue
            if read.history_read:
                new_marks[lib_id] = next_mark(self, read, marks.get(lib_id), failed)
            else:
                self._unread_library(lib_id)
            try:
                lib_set = _coerce_lib_ids([lib_id])
            except ValueError:
                logger.warning(
                    "scanner.lib_sync.malformed_lib_id lib_id=%r — skipping "
                    "orphan removal for this library",
                    lib_id,
                )
                continue
            summary["removed"] += remove_orphans(
                self._conn, read.listed, lib_set, listed_since=self._started_at
            )
            self._conn.commit()
        summary["removed"] += self._remove_items_of_gone_libraries()
        repository.restore_progress(self._conn)
        self._settle_keeps()
        begin_write(self._conn)
        write_marks(self._conn, new_marks)
        self._conn.commit()

    def _settle_keeps(self) -> None:
        """Let every key of a kept title have what its keep means, now that all are stored."""
        begin_write(self._conn)
        repository.carry_film_keeps(self._conn)
        repository.carry_stray_keeps(self._conn)
        repository.cancel_deletions_kept_under_another_key(self._conn)
        self._conn.commit()

    def _upsert_item_isolated(self, f: PlexItemFetch) -> bool:
        """Upsert one item inside its own savepoint; return False if it failed.

        A failure rolls back only this item so the rest of the library
        still syncs.
        """
        if self._was_removed(f):
            return True
        try:
            with item_savepoint(self._conn):
                _phase_upsert_item(
                    self._conn, f, self._import_dates, f.media_type, self._listed_keys
                )
        except (KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
            # rationale: per-item isolation, same narrow set as the scan loop
            logger.exception(
                "Library sync item failed (plex_rating_key=%s)",
                f.item.get("plex_rating_key", "?"),
            )
            return False
        return True

    def _was_removed(self, f: PlexItemFetch) -> bool:
        """Whether mediaman removed the item and none of its files is there: Plex goes on listing
        it until it has emptied its trash."""
        key = f.item["plex_rating_key"]
        row = self._conn.execute(
            f"SELECT MAX(created_at) AS removed_at, {_STORED_SINCE} FROM audit_log a"  # nosec B608
            f" WHERE media_item_id = ? AND {_REMOVED}",
            (key,),
        ).fetchone()
        if row["removed_at"] is None or not _is_older(row["added_at"], row["removed_at"]):
            return False
        return self._all_gone(_files_of(f.item), f.library_id)

    def removed_keys(self, library_id: str, listed: Mapping[str, str]) -> set[str]:
        """Which of the keys *listed* by Plex, each with that of the film or show to read it by, are
        of what mediaman removed and no file is back of. Plex is asked for the files it has for each
        now: one fetched again keeps its key and may have another file name."""
        # rationale: fixed fragments; every value is bound
        rows = self._conn.execute(
            "SELECT a.media_item_id AS key, MAX(a.created_at) AS removed_at, mi.*"  # nosec B608
            " FROM audit_log a LEFT JOIN media_items mi ON mi.id = a.media_item_id"
            f" WHERE {_REMOVED} AND a.media_item_id IN (SELECT value FROM json_each(?))"
            " GROUP BY a.media_item_id",
            (json.dumps(sorted(listed)),),
        ).fetchall()
        gone = {
            row["key"]
            for row in rows
            if _is_older(row["added_at"], row["removed_at"])
            and (row["id"] is None or self._all_gone(title_files(row), library_id))
        }
        if not gone:
            return gone
        read = (
            self._plex.read_shows
            if self._library_types[library_id] == "show"
            else self._plex.read_movies
        )
        for item in read(library_id, sorted({listed[key] for key in gone})):
            files = _files_of(self.placed(library_id, item))
            if not self._all_gone(files, library_id):
                gone.discard(item["plex_rating_key"])
        return gone

    def _all_gone(self, files: Collection[str], library_id: str) -> bool:
        """Whether none of *files*, of a title of the library, is on its disk, which answers."""
        folders = _get_setting(self._conn, "disk_thresholds", default={})
        config = folders.get(library_id) if isinstance(folders, dict) else None
        folder = config.get("path") if isinstance(config, dict) else None
        if not files or not isinstance(folder, str) or not folder.strip():
            return False
        library = os.path.normpath(folder.strip())
        return all(_gone_reads.read_all(files, lambda path: _is_gone(path, library)).values())

    def run_scan(self) -> ScanSummary:
        """Execute a full scan and return a summary dict.

        Returns:
            Dict with the following integer keys:

            - ``scanned``: total items examined across all libraries.
            - ``errors``: items that raised an unexpected exception during processing,
              and libraries Plex failed to answer for.
            - ``removed``: orphaned DB rows whose Plex rating key no longer exists.
            - ``left_out``: why each library Plex was not read for was left out, by its id.
        """
        self._started_at = now_iso()
        self._listed_keys = set()
        self._left_out = {}
        self._unread_places = set()
        summary = {
            "scanned": 0,
            "errors": 0,
            "removed": 0,
        }
        from mediaman.domain.eviction.run import PASS_LOCK

        # The scan stores and prunes titles: it waits for an eviction pass, and none begins
        # until it is done; the follow-ups after it leave the library alone.
        try:
            with PASS_LOCK:
                try:
                    # The engine's dates are read here, never inside a write transaction.
                    self._import_dates.ensure_loaded()
                    seen_by_lib = self._scan_all_libraries(summary)
                    self._cleanup_orphans_per_library(seen_by_lib, summary)
                except BaseException:
                    self._roll_back_failed_run()
                    raise
        finally:
            # Libraries committed before a failure are already in the DB.
            watch_catalog.clear_library_index()
        self._run_post_scan_followups()
        return {
            "scanned": summary["scanned"],
            "errors": summary["errors"],
            "removed": summary["removed"],
            "left_out": self._left_out,
        }

    def _scan_all_libraries(self, summary: dict[str, int]) -> dict[str, set[str]]:
        """Run the per-library scan and return the ``lib_id -> seen-keys`` map.

        Each library commits separately (per-library commit boundary) so
        a SIGKILL mid-scan can only roll back the in-flight library, not
        every successful upsert from earlier libraries. All are stored
        before the last watch of each is settled, so an item has the
        watches of its title in every library. One Plex does not list, that
        is of a type the scanner does not support, or that Plex fails to
        answer for is left out: nothing of it is pruned in this run.
        """
        self._place_paths()
        begin_write(self._conn)
        repository.carry_stranded_keeps(self._conn)
        self._conn.commit()
        seen_by_lib: dict[str, set[str]] = {}
        stored: list[PlexItemFetch] = []
        for lib_id in self._library_ids:
            if (reason := self._unreadable(lib_id)) is not None:
                self._leave_out(lib_id, reason, summary)
                continue

            lib_type = self._library_types[lib_id]
            seen: set[str] = set()
            scan_library = scan_tv_library if lib_type == "show" else scan_movie_library
            try:
                stored_here = scan_library(self, lib_id, summary, seen)
            except _FETCH_ERRORS:
                # skip-one-bad-library — a fetch failure must not abort other libraries
                logger.exception("Scan left out library %s: Plex failed to answer for it", lib_id)
                self._conn.rollback()
                self._leave_out(lib_id, "Plex failed to answer for it", summary)
                continue
            seen_by_lib[lib_id] = seen
            stored += stored_here
            self._conn.commit()
        self._settle_keeps()
        settle_watches(self, stored, summary)
        self._conn.commit()
        self._record_unread_history()
        return seen_by_lib

    def _record_unread_history(self) -> None:
        """Record where the titles are whose last watch this run could not read; eviction waits."""
        begin_write(self._conn)
        repository.write_history_unread(self._conn, self._unread_places)
        self._conn.commit()

    def _unread_library(self, lib_id: str) -> None:
        """Note every stored title of library *lib_id* as one whose last watch is not known."""
        if lib_id.isdecimal():
            ids = repository.fetch_ids_in_libraries(self._conn, [int(lib_id)])
            self._unread_places.update(repository.fetch_places(self._conn, ids))

    def _unreadable(self, lib_id: str) -> str | None:
        """Return why library *lib_id* cannot be read whatever Plex answers, or None."""
        lib_type = self._library_types.get(lib_id)
        if lib_type is None:
            logger.warning(
                "engine.unknown_library_type lib_id=%s — left out; Plex does not list it. "
                "Untick it in Settings if it is gone.",
                lib_id,
            )
            return "Plex does not list it"
        if lib_type not in {"movie", "show"}:
            logger.warning(
                "engine.unsupported_library_type lib_id=%s type=%s — left out; only 'movie' "
                "and 'show' libraries are supported.",
                lib_id,
                lib_type,
            )
            return "Plex lists it as neither films nor shows"
        return None

    def _leave_out(self, lib_id: str, reason: str, summary: dict[str, int]) -> None:
        """Note that nobody knows what library *lib_id* holds now, nor who watched it."""
        summary["errors"] += 1
        self._left_out[lib_id] = reason
        self._unread_library(lib_id)

    def _cleanup_orphans_per_library(
        self, seen_by_lib: dict[str, set[str]], summary: dict[str, int]
    ) -> None:
        """Remove orphan ``media_items`` rows for each library independently.

        Each library is evaluated alone so a single library's empty
        result cannot wipe items belonging to another library.
        """
        for lib_id, seen in seen_by_lib.items():
            try:
                lib_set = _coerce_lib_ids([lib_id])
            except ValueError:
                logger.warning(
                    "scanner.run_scan.malformed_lib_id lib_id=%r — "
                    "skipping orphan removal for this library",
                    lib_id,
                )
                continue
            summary["removed"] += remove_orphans(
                self._conn, seen, lib_set, listed_since=self._started_at
            )
        summary["removed"] += self._remove_items_of_gone_libraries()
        repository.restore_progress(self._conn)
        self._conn.commit()

    def _run_post_scan_followups(self) -> None:
        """Read people's Plex plays, make their own picks and send the newsletter.

        Picks are made FIRST so the newsletter reflects this week's picks
        rather than last week's — the cards are loaded from the
        ``user_picks`` table that _refresh_people, which needs the plays
        _read_plays brings, writes; stored picks TMDB holds for adult titles
        are dropped before, and people's taste portraits are brought up to
        date just before their picks. A failure of any step is logged and the
        next one still runs: none may abort a successful scan.
        """
        try:
            _read_plays(self._conn, self._secret_key)
        except Exception:  # rationale: what Plex holds for a person must not cost a scan
            logger.exception("Reading Plex plays failed — scan results unaffected")
        try:
            _prune_old_picks(self._conn)
        except sqlite3.Error:
            logger.exception("Old picks were not removed — scan results unaffected")
        if _get_bool_setting(self._conn, "suggestions_enabled", default=True):
            try:
                _drop_adult_picks(self._conn, self._secret_key)
            except Exception:  # rationale: what TMDB answers must never cost a scan
                logger.exception("Adult picks were not dropped — scan results unaffected")
            try:
                _refresh_portraits(self._conn, secret_key=self._secret_key)
            except Exception:  # rationale: what a model answers must never cost a scan
                logger.exception("Taste portraits failed — scan results unaffected")
            try:
                _refresh_people(self._conn, self._plex, secret_key=self._secret_key)
            except Exception:  # rationale: what a model answers must never cost a scan
                logger.exception("Own picks failed — scan results unaffected")
        try:
            _send_newsletter(conn=self._conn, secret_key=self._secret_key)
        except (
            PlexApiException,
            requests.RequestException,
            SafeHTTPError,
            sqlite3.Error,
            NewsletterConfigError,
            ValueError,
        ):
            # Half-configured email raises NewsletterConfigError or ValueError;
            # neither may fail a scan whose library is already stored.
            logger.exception("Newsletter sending failed — scan results unaffected")

    def _remove_items_of_gone_libraries(self) -> int:
        """Record when each library Plex does not list was first found gone, and prune those.

        Pruned, while _PRUNE_GONE_LIBRARIES is on, are the items of each that Plex
        still does not list an hour later. No scan of a listed library would, and
        while they are stored they hold back the deletion of what is at their
        paths. One look is not enough, however few the items: an answer may lack
        a library that is there. An empty list of libraries says nothing, and one
        Plex failed to give ends the run before it starts. A library that is only
        unticked in Settings keeps its items.
        """
        if not self._library_types:
            return 0
        begin_write(self._conn)
        before = self._read_gone_since()
        ids = fetch_gone_library_ids(self._conn, self._library_types)
        gone = {lib_id: before.get(lib_id) or now_iso() for lib_id in ids}
        if gone != before:
            logger.warning("engine.gone_libraries now=%s before=%s", gone, before)
            self._conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (_GONE_LIBRARIES_KEY, json.dumps(gone), now_iso()),
            )
        if not _PRUNE_GONE_LIBRARIES:
            return 0
        removed = 0
        for lib_id, since in gone.items():
            if not self._began_after(since, _GONE_FOR):
                continue
            listed = self._listed_keys.intersection(
                repository.fetch_ids_in_libraries(self._conn, [lib_id])
            )
            removed += remove_orphans(
                self._conn, listed, {lib_id}, listed_since=self._started_at, confirmed=True
            )
        return removed

    def _read_gone_since(self) -> dict[int, str]:
        """Return when each library was first found gone; a record that cannot be read is none."""
        try:
            stored = json.loads(repository.read_setting(self._conn, _GONE_LIBRARIES_KEY) or "{}")
        except ValueError:
            return {}
        if not isinstance(stored, dict):
            return {}
        return {
            int(lib_id): since
            for lib_id, since in stored.items()
            if lib_id.isdecimal() and self._is_past(since)
        }

    @staticmethod
    def _is_past(moment: object) -> bool:
        parsed = _parse_iso_utc(moment) if isinstance(moment, str) else None
        return parsed is not None and parsed <= now_utc()

    def _began_after(self, moment: str, delay: timedelta) -> bool:
        """Return True if the current run began at least *delay* after *moment*.

        What it lists was read after it began, so it is a look of its own.
        """
        began, earlier = _parse_iso_utc(self._started_at), _parse_iso_utc(moment)
        return began is not None and earlier is not None and began - earlier >= delay
