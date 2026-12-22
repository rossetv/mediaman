"""Delete a library item through Radarr or Sonarr: preview what a delete would do, then confirm it.

With the download engine on, the engine forgets the title's files and mediaman removes them
itself, through the same guarded removal as a scheduled deletion; no Radarr or Sonarr is asked.

The web route and the Claude tools both delete through `delete_confirm`, so they share one
safety path: admin only, the daily password allowance, the rate limit, the keep and
running-deletion checks, the playing check, Radarr/Sonarr verified against the files Plex
reports, the delete intent written before the delete is sent, and the audit row after it.
`delete_preview` runs the checks that need no delete and deletes nothing.

Each item goes through the same two-phase, three-transaction layout, deliberately split:

1. Snapshot transaction: read the media row and capture identifiers, then release the lock.
2. External Arr calls with no DB transaction held, since a seconds-long round-trip would
   block every other SQLite writer. The live Radarr/Sonarr entry is checked strictly against
   the files Plex reports, the keep is checked again, and only then is the delete sent. Any
   failed check refuses with nothing written. A delete-intent row is persisted before the
   delete so a crash between it and the cleanup can be reconciled.
3. Cleanup transaction: audit row and deleted-media identity, prune scheduled_actions, drop
   the media_items row, mark the intent complete.

Items are deleted in turn; a failure stops the rest and names the ids already deleted.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import requests

if TYPE_CHECKING:
    import sqlite3

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition._room import plex_sessions
from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
from mediaman.domain.acquisition.base import ArrClient, ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.match import verify_movie, verify_season
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, MediaFile
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.library.scanner.deletions import (
    EngineItem,
    read_engine_removal,
    why_not_deletable,
)
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    fetch_tracked_paths_in_folders,
    mark_for_unmonitor,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage import (
    DeletionRefused,
    delete_tracked_files,
    remove_empty_folders,
    still_on_disk,
    unavailable_folder,
)
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository.delete_intents import (
    _confirm_delete_intent,
    _fail_delete_intent,
    _is_not_found,
    _last_delete_failed,
    _record_delete_intent,
)
from mediaman.web.repository.library_api import (
    DeletionRunning,
    Kept,
    MediaDeleteSnapshot,
    NotFound,
    finalise_delete_in_tx,
    other_item_uses_paths,
    recheck_deletable,
    snapshot_media_for_delete,
    tracked_files_of_same_title,
)

logger = logging.getLogger(__name__)

# Per-admin cap on delete triggers.  Each call initiates an Arr delete which
# may trigger a rename/move on disk; tighter than keep: 20 per minute /
# 300 per day per actor.
_DELETE_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=300,
    key="actor",
)

# Deletes one session may make in a day without the password entered again lately.
_DELETES_WITHOUT_PASSWORD = RateLimiter(max_attempts=3, window_seconds=86_400, key="actor")

# The same cap counted per user, for callers that have no browser session.
_USER_DELETES_WITHOUT_PASSWORD = RateLimiter(max_attempts=3, window_seconds=86_400, key="actor")

# The most seasons of one show a single request may delete.
MAX_SEASONS = 200


class DeleteRefused(Exception):
    """A delete was refused or did not finish; *deleted* lists the ids already deleted."""

    def __init__(
        self,
        message: str | None,
        *,
        status: int = 409,
        error: str = "delete_refused",
        extra: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message or error)
        self.message = message
        self.status = status
        self.error = error
        self.extra = extra or {}
        self.deleted: list[str] = []


def _kept() -> DeleteRefused:
    return DeleteRefused(
        "This item is kept, so it cannot be deleted. Remove its keep first.", error="kept"
    )


_ARR_ERRORS = (SafeHTTPError, requests.RequestException, ArrError, ValueError)


def _lookup[T](service: str, what: str, fetch: Callable[[], T], *, missing: str | None = None) -> T:
    """Run a Radarr/Sonarr read made before a delete, turning any failure into a refusal.

    A 404 here is never taken as "already gone": the item may live under
    another id, so nothing is deleted. *missing* replaces the message of that refusal.
    """
    try:
        return fetch()
    except _ARR_ERRORS as exc:
        if _is_not_found(exc):
            raise DeleteRefused(
                missing or f"{service} has no entry for this {what}; nothing was deleted"
            ) from exc
        logger.warning("%s lookup failed before a delete: %s", service, exc)
        raise DeleteRefused(
            f"Couldn’t check this {what} in {service}; nothing was deleted",
            status=502,
            error="upstream_check_failed",
        ) from exc


def _recheck(conn: sqlite3.Connection, media_id: str) -> None:
    try:
        recheck_deletable(conn, media_id)
    except Kept as exc:
        raise _kept() from exc
    except NotFound as exc:
        raise DeleteRefused(
            "This item is no longer in the library. Refresh the page.", error="not_in_library"
        ) from exc
    except DeletionRunning as exc:
        raise DeleteRefused(_DELETION_RUNNING_MESSAGE) from exc


_SECOND_ITEM_MESSAGE = (
    "More than one library item matches this {entry}, so mediaman cannot tell which "
    "copy {service} would delete; nothing was deleted"
)

_DELETION_RUNNING_MESSAGE = (
    "A scheduled deletion of this item is in progress; nothing was deleted. "
    "Try again once it finishes."
)


def _tracked_paths(snapshot: MediaDeleteSnapshot) -> list[str]:
    return [
        path
        for entry in snapshot.tracked_files or ()
        if isinstance(path := entry.get("path"), str) and path
    ]


def _local_folders(paths: list[str], arr_folder: object, levels: int) -> set[str]:
    """Return mediaman's own path of the Radarr/Sonarr folder *arr_folder*.

    Radarr/Sonarr may mount the storage elsewhere, so the folder is found as
    the parent (up to *levels* up) of a tracked file whose name matches.
    """
    if not isinstance(arr_folder, str):
        return set()
    name = arr_folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    found = set()
    for path in paths:
        for parent in list(PurePosixPath(path).parents)[:levels]:
            if name and parent.name == name:
                found.add(str(parent))
                break
    return found


# How long a file may outlive the delete Radarr/Sonarr answered.
_LOCAL_GONE_WAIT_SECONDS = 5.0


def _on_disk(paths: list[str]) -> list[str]:
    return [path for path in paths if os.path.lexists(path)]


def _still_on_disk(paths: list[str]) -> list[str]:
    return still_on_disk(paths, wait_seconds=_LOCAL_GONE_WAIT_SECONDS)


def _upstream_failed(service: str) -> DeleteRefused:
    return DeleteRefused(
        f"{service} did not finish the delete, so it is still in the library. Press Delete again.",
        status=502,
        error="upstream_delete_failed",
    )


def _unconfirmed(message: str) -> DeleteRefused:
    return DeleteRefused(message, error="delete_unconfirmed")


_RADARR_GONE_MESSAGE = (
    "Radarr no longer has this movie, so mediaman could not confirm its files are gone. "
    "The next library scan will update it."
)
_SONARR_GONE_MESSAGE = (
    "Sonarr no longer has this show, so mediaman could not confirm the season’s files "
    "are gone. The next library scan will update it."
)
_LOCAL_FILES_LEFT_MESSAGE = (
    "{service} answered the delete, but a file of this {what} is still on disk, so "
    "mediaman did not book it as deleted. The next library scan will update it."
)
_RADARR_ID_UNKNOWN_MESSAGE = (
    "Radarr does not list this movie under the id mediaman has, and its files are not on "
    "disk, so it may already be deleted. Nothing was deleted now; the next library scan "
    "will update it."
)
_RADARR_NO_ENTRY_MESSAGE = (
    "Radarr has no entry for this movie and its files are not on disk, so it may already "
    "be deleted. Nothing was deleted now; the next library scan will update it."
)
_SONARR_NO_FILES_BUT_ON_DISK_MESSAGE = (
    "Sonarr lists no files for this season, but one is still on disk or its folder may not "
    "be mounted, so mediaman did not book it as deleted. The next library scan will update it."
)
_SONARR_FILES_LEFT_MESSAGE = (
    "Sonarr still lists files of this season after the delete, so mediaman could not "
    "confirm they are gone. Nothing was booked as deleted; press Delete again."
)


def _delete_movie(
    client: ArrClient,
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    username: str,
    sent: list[str],
) -> tuple[int, str | DeleteRefused]:
    """Verify the movie against Radarr, then delete it with its files and an import exclusion.

    Returns (intent_id, success message) or (intent_id, error response).

    Raises:
        DeleteRefused: when a check failed before anything was deleted.
    """
    title = snapshot.title
    tmdb_id = snapshot.tmdb_id
    if not tmdb_id:
        raise DeleteRefused("Plex has no TMDB id for this movie; nothing was deleted")
    radarr_id = snapshot.radarr_id
    # A 404 never books the item: a mount that is down also makes paths look gone.
    tracked = _tracked_paths(snapshot)
    if tracked and not _on_disk(tracked):
        missing = _RADARR_ID_UNKNOWN_MESSAGE if radarr_id else _RADARR_NO_ENTRY_MESSAGE
    else:
        missing = "Radarr has no entry for this movie; nothing was deleted"
    entry: RadarrMovie | None
    if radarr_id:
        entry = _lookup(
            "Radarr", "movie", lambda: client.get_movie_by_id(radarr_id), missing=missing
        )
    else:
        entry = _lookup(
            "Radarr", "movie", lambda: client.get_movie_by_tmdb(tmdb_id), missing=missing
        )
    entry_id = entry.get("id") if entry else None
    if not entry or not isinstance(entry_id, int):
        raise DeleteRefused(missing)
    match = verify_movie(entry, tmdb_id=tmdb_id, tracked_files=snapshot.tracked_files)
    if not match.ok:
        raise DeleteRefused(match.reason)
    if any(
        verify_movie(entry, tmdb_id=tmdb_id, tracked_files=other).ok
        for other in tracked_files_of_same_title(conn, media_id, tmdb_id=tmdb_id)
    ):
        raise DeleteRefused(_SECOND_ITEM_MESSAGE.format(entry="Radarr movie", service="Radarr"))
    # Radarr's deleteFiles removes the whole movie folder.
    folders = _local_folders(_tracked_paths(snapshot), entry.get("path"), 1)
    if not folders:
        raise DeleteRefused(
            "mediaman could not find Radarr’s folder among this movie’s files; nothing was deleted"
        )
    if other_item_uses_paths(conn, media_id, folders=folders):
        raise DeleteRefused("Another library item uses files in this folder; nothing was deleted")
    _recheck(conn, media_id)
    # A file mediaman cannot see tells nothing, so only the visible ones are watched.
    on_disk_before = _on_disk(_tracked_paths(snapshot))

    intent_id = _record_delete_intent(conn, media_id, "radarr", str(entry_id))
    sent.append(media_id)
    failed_detail = f"Radarr did not confirm the delete of '{title}' by {username}"
    try:
        client.delete_movie(entry_id)
        logger.info("Deleted '%s' via Radarr (id %s, with files + exclusion)", title, entry_id)
        if _still_on_disk(on_disk_before):
            _fail_delete_intent(
                conn,
                intent_id,
                media_id,
                failed_detail,
                "A file of this movie is still on disk",
                actor=username,
            )
            return intent_id, _unconfirmed(
                _LOCAL_FILES_LEFT_MESSAGE.format(service="Radarr", what="movie")
            )
    except _ARR_ERRORS as exc:
        _fail_delete_intent(conn, intent_id, media_id, failed_detail, str(exc), actor=username)
        if _is_not_found(exc):
            logger.info("Radarr answered 404 deleting id %s for '%s'", entry_id, title)
            return intent_id, _unconfirmed(_RADARR_GONE_MESSAGE)
        logger.exception("Radarr delete failed for '%s'", title)
        return intent_id, _upstream_failed("Radarr")
    # rationale: any other error is still an unconfirmed delete; close the
    # intent so the reconcile cannot book the item deleted.
    except Exception as exc:
        _fail_delete_intent(conn, intent_id, media_id, failed_detail, str(exc), actor=username)
        raise
    return intent_id, (
        f"Deleted '{title}' through Radarr; files removed and added to the import exclusion list"
    )


def _season_files_may_remain(paths: list[str], series_path: object, roots: list[str]) -> bool:
    """True when a file of the season is on disk, or may be under a dropped mount.

    Sonarr leaves the emptied season folder behind, so an empty folder inside
    the show's folder is no sign of a dropped mount: the show's folder holding
    it has content. Any other empty, missing or unreadable folder is.
    """
    if _on_disk(paths):
        return True
    if not roots:
        return False
    series_folders = {Path(folder).resolve() for folder in _local_folders(paths, series_path, 2)}
    for path in paths:
        folder = unavailable_folder(path, roots)
        if folder is None:
            continue
        if not any(series in Path(folder).parents for series in series_folders):
            return True
        try:
            with os.scandir(folder) as entries:
                if next(entries, None) is not None:
                    return True
        except OSError:
            return True
    return False


def _delete_season(
    client: ArrClient,
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    username: str,
    sent: list[str],
) -> tuple[int, str | DeleteRefused]:
    """Verify the season against Sonarr, delete its files and unmonitor it.

    The show stays in Sonarr: removing it would drop its future seasons and
    any file Sonarr holds outside this season. A failure after the season
    files were removed keeps the DB row: Sonarr did not confirm the whole
    delete. Deleting again then finds no files in Sonarr, so it only
    unmonitors the season and books the delete.

    Raises:
        DeleteRefused: when a check failed before anything was deleted.
    """
    title = snapshot.title
    tvdb_id = snapshot.tvdb_id
    season_num = snapshot.season_number
    if not tvdb_id:
        raise DeleteRefused("Plex has no TVDB id for this show; nothing was deleted")
    if season_num is None:
        raise DeleteRefused("mediaman does not know this season’s number; nothing was deleted")
    sonarr_id = snapshot.sonarr_id
    series: SonarrSeries | None
    if sonarr_id:
        series = _lookup("Sonarr", "show", lambda: client.get_series_by_id(sonarr_id))
    else:
        series = _lookup("Sonarr", "show", lambda: client.get_series_by_tvdb(tvdb_id))
    sid = series.get("id") if series else None
    if not series or not isinstance(sid, int):
        raise DeleteRefused("Sonarr has no entry for this show; nothing was deleted")
    episode_files = _lookup("Sonarr", "show", lambda: client.get_episode_files(sid))
    # Only a failed last delete of this season explains a season Sonarr
    # lists no files for; any other such season is refused.
    finishing = not any(
        ef.get("seasonNumber") == season_num for ef in episode_files
    ) and _last_delete_failed(conn, media_id, "sonarr", str(sid))
    match = verify_season(
        series,
        episode_files,
        tvdb_id=tvdb_id,
        season_number=season_num,
        tracked_files=snapshot.tracked_files,
        files_already_deleted=finishing,
    )
    if not match.ok:
        raise DeleteRefused(match.reason)
    others = tracked_files_of_same_title(conn, media_id, tvdb_id=tvdb_id, season_number=season_num)
    if any(
        verify_season(
            series,
            episode_files,
            tvdb_id=tvdb_id,
            season_number=season_num,
            tracked_files=other,
            files_already_deleted=finishing,
        ).ok
        for other in others
    ):
        raise DeleteRefused(_SECOND_ITEM_MESSAGE.format(entry="Sonarr season", service="Sonarr"))
    verified_ids = {
        ef["id"]
        for ef in episode_files
        if ef.get("seasonNumber") == season_num and isinstance(ef.get("id"), int)
    }
    tracked_paths = _tracked_paths(snapshot)
    if other_item_uses_paths(conn, media_id, files=tracked_paths):
        raise DeleteRefused("Another library item uses files of this season; nothing was deleted")
    if finishing and _season_files_may_remain(
        tracked_paths, series.get("path"), read_delete_allowed_roots_setting(conn)
    ):
        raise DeleteRefused(_SONARR_NO_FILES_BUT_ON_DISK_MESSAGE)
    _recheck(conn, media_id)
    on_disk_before = _on_disk(tracked_paths)

    intent_id = _record_delete_intent(conn, media_id, "sonarr", str(sid))
    sent.append(media_id)
    files_removed = False

    def failed_detail() -> str:
        detail = f"Sonarr did not confirm the delete of '{title}' S{season_num} by {username}"
        if files_removed:
            detail += "; its season files were removed"
        return detail

    try:
        if not finishing:
            client.delete_episode_files(sorted(verified_ids))
        # Any file left in the season counts, not only the verified ones: an
        # upgrade imported during the delete is still on disk.
        if any(ef.get("seasonNumber") == season_num for ef in client.get_episode_files(sid)):
            _fail_delete_intent(
                conn,
                intent_id,
                media_id,
                failed_detail(),
                "Sonarr still lists files of this season",
                actor=username,
            )
            return intent_id, _unconfirmed(_SONARR_FILES_LEFT_MESSAGE)
        files_removed = True
        client.unmonitor_season(sid, season_num)
        logger.info("Deleted season files for '%s' S%s via Sonarr", title, season_num)
        if _still_on_disk(on_disk_before):
            _fail_delete_intent(
                conn,
                intent_id,
                media_id,
                failed_detail(),
                "A file of this season is still on disk",
                actor=username,
            )
            return intent_id, _unconfirmed(
                _LOCAL_FILES_LEFT_MESSAGE.format(service="Sonarr", what="season")
            )
    except _ARR_ERRORS as exc:
        _fail_delete_intent(conn, intent_id, media_id, failed_detail(), str(exc), actor=username)
        if _is_not_found(exc):
            logger.info("Sonarr answered 404 deleting series %s for '%s'", sid, title)
            return intent_id, _unconfirmed(_SONARR_GONE_MESSAGE)
        logger.exception("Sonarr delete failed for '%s'", title)
        return intent_id, _upstream_failed("Sonarr")
    # rationale: any other error is still an unconfirmed delete; close the
    # intent so the reconcile cannot book the item deleted.
    except Exception as exc:
        _fail_delete_intent(conn, intent_id, media_id, failed_detail(), str(exc), actor=username)
        raise
    return intent_id, f"Season {season_num} of {title} deleted through Sonarr and unmonitored"


def _run_arr_delete_branch(
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    secret_key: str,
    username: str,
    sent: list[str],
) -> tuple[int, str | DeleteRefused]:
    """Delete the item through Radarr (movie) or Sonarr (season).

    *media_id* joins *sent* once its delete-intent is written, before the delete is asked
    for, so an error that follows still leaves it counted.

    Returns (intent_id, success message) or (intent_id, error response).

    Raises:
        DeleteRefused: when a check failed before anything was deleted.
    """
    if snapshot.media_type == "movie":
        client = build_radarr_from_db(conn, secret_key)
        if client is None:
            raise DeleteRefused("Radarr is not set up, so mediaman cannot delete this movie")
        return _delete_movie(
            client, snapshot, conn=conn, media_id=media_id, username=username, sent=sent
        )
    sonarr_client = build_sonarr_from_db(conn, secret_key)
    if sonarr_client is None:
        raise DeleteRefused("Sonarr is not set up, so mediaman cannot delete this season")
    return _delete_season(
        sonarr_client, snapshot, conn=conn, media_id=media_id, username=username, sent=sent
    )


_ENGINE_FILES_LEFT_MESSAGE = (
    "A file of this {what} is still on disk, so mediaman did not book it as deleted. "
    "Press Delete again, or the next library scan will update it."
)


def _run_engine_delete_branch(
    engine: Engine,
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    username: str,
    sent: list[str],
) -> tuple[int, str | DeleteRefused]:
    """Remove the movie's or season's files from the delete folders: the files Plex lists, and
    those the engine holds of it that Plex does not. Then have the engine forget it.

    Every path is checked before anything is removed, so a refusal changes nothing. A file
    that fails to go keeps the title in the engine, so the next press removes it and forgets
    the title then. A file that also holds an episode of another season stays, and the season
    is deleted without it. A file another item tracks stays. A title the engine does not hold,
    or holds in another folder, has only Plex's files removed. *media_id* joins *sent* once its
    delete intent is written.

    Returns (intent_id, success message) or (intent_id, error response).

    Raises:
        DeleteRefused: when a check failed before anything was changed.
    """
    title = snapshot.title
    movie = snapshot.media_type == "movie"
    what = "movie" if movie else "season"
    season = None if movie else snapshot.season_number
    if not movie and season is None:
        raise DeleteRefused("mediaman does not know this season’s number; nothing was deleted")
    roots = read_delete_allowed_roots_setting(conn)
    if not roots:
        raise DeleteRefused(
            "No delete folders are set in Settings, so mediaman cannot remove files; "
            "nothing was deleted"
        )
    tracked = _tracked_paths(snapshot)
    if not tracked:
        raise DeleteRefused(
            f"mediaman does not know this {what}’s files yet; the next library scan records "
            "them. Nothing was deleted"
        )
    if other_item_uses_paths(conn, media_id, files=tracked):
        raise DeleteRefused(f"Another library item uses files of this {what}; nothing was deleted")
    item = EngineItem(movie, snapshot.tmdb_id, snapshot.tvdb_id, season, tracked)
    try:
        found = read_engine_removal(engine, [item])
    except EngineUnavailable as exc:
        raise DeleteRefused(arr_or_engine.STARTING, status=503, error="engine_starting") from exc
    except EngineError as exc:
        raise DeleteRefused(
            f"The download engine could not be asked about this {what}; nothing was deleted",
            status=502,
            error="upstream_check_failed",
        ) from exc
    norm = os.path.normpath
    plex = {norm(path) for path in tracked}
    if plex <= found.shared:
        raise DeleteRefused(
            "Every file of this season also holds episodes of another season, which stays; "
            "nothing was deleted"
        )
    extra = {
        norm(f.path): f
        for target in found.targets
        for f in target.files
        if norm(f.path) not in plex
    }
    beside = fetch_tracked_paths_in_folders(
        conn, {os.path.dirname(path) for path in [*tracked, *extra]}, [media_id]
    )
    protected = found.kept | beside
    staying = {norm(path) for path in protected}
    for path in sorted((plex | set(extra)) - staying):
        if (refusal := why_not_deletable(path, roots)) is not None:
            raise DeleteRefused(f"{refusal}; nothing was deleted")
    for path in tracked:
        if (folder := unavailable_folder(path, roots)) is not None:
            raise DeleteRefused(
                f"{folder} is empty or not mounted, so mediaman cannot tell what is on disk; "
                "nothing was deleted"
            )
    _recheck(conn, media_id)
    on_disk_before = _on_disk([path for path in tracked if norm(path) not in found.shared])
    target = f"{'movie' if movie else 'tv'}:{snapshot.tmdb_id or ''}:"
    target += "" if season is None else str(season)
    intent_id = _record_delete_intent(conn, media_id, "engine", target)
    sent.append(media_id)
    failed_detail = f"The {what} '{title}' was not deleted for {username}"
    entries = [
        *(snapshot.tracked_files or []),
        *({"path": f.path, "size": f.size_bytes} for f in extra.values()),
    ]
    try:
        result = delete_tracked_files(entries, allowed_roots=roots, protected_paths=protected)
    except (DeletionRefused, OSError) as exc:
        _fail_delete_intent(conn, intent_id, media_id, failed_detail, str(exc), actor=username)
        logger.warning("media.delete_engine_refused id=%s — %s", media_id, exc)
        return intent_id, _unconfirmed(f"Not deleted: {exc}. Press Delete again.")
    _remove_bare_folders(result.removed, roots)
    failed = {norm(path) for path, _ in result.failed}
    tried = {norm(str(entry["path"])) for entry in entries}
    # A file another item tracks stays, and the delete is not booked: so the title stays too.
    kept_back = plex & {norm(path) for path in result.skipped_protected} - found.shared
    late: list[MediaFile] = []
    # The engine writes on this thread's connection, so nothing may be left open here.
    conn.commit()
    for each in found.targets if not kept_back else ():
        if {norm(f.path) for f in each.files} & failed:
            continue
        try:
            given = engine.forget_files(each.key, each.season)
        # rationale: the files are gone, so the intent stays open without an error: the reconcile
        # has the engine forget the title before it books the delete, and books nothing while
        # the engine still holds it. Closing it would leave a title wanted with dead files.
        except Exception as exc:
            if isinstance(exc, EngineError):
                return intent_id, DeleteRefused(
                    f"The files were removed, but the download engine did not forget this {what}. "
                    "Press Delete again.",
                    status=502,
                    error="upstream_delete_failed",
                )
            raise
        late += [f for f in given if norm(f.path) not in tried | staying]
    if late:
        # Imported between the read and the forget: given back, so mediaman's to remove.
        try:
            more = delete_tracked_files(
                [{"path": f.path, "size": f.size_bytes} for f in late],
                allowed_roots=roots,
                protected_paths=protected,
            )
            _remove_bare_folders(more.removed, roots)
        except (DeletionRefused, OSError) as exc:
            logger.warning("media.delete_engine_late_files_left id=%s — %s", media_id, exc)
    left = failed or kept_back or _still_on_disk(on_disk_before)
    if left:
        _fail_delete_intent(
            conn,
            intent_id,
            media_id,
            failed_detail,
            f"A file of this {what} is still on disk",
            actor=username,
        )
        return intent_id, _unconfirmed(_ENGINE_FILES_LEFT_MESSAGE.format(what=what))
    logger.info("Deleted '%s' through the download engine", title)
    if movie:
        return intent_id, f"Deleted '{title}'; its files were removed"
    done = f"Season {season} of {title} deleted"
    if shared := len(plex & found.shared):
        stays = (
            "One file stays: it also holds"
            if shared == 1
            else f"{shared} files stay: they also hold"
        )
        return intent_id, f"{done}. {stays} episodes of another season"
    return intent_id, f"{done}; its files were removed"


def _mark_for_arrs(conn: sqlite3.Connection, snapshot: MediaDeleteSnapshot, media_id: str) -> None:
    """Leave the mark a scheduled deletion leaves, so Radarr/Sonarr are told of this delete
    should the download engine be switched off again."""
    row = conn.execute(
        "SELECT id FROM audit_log WHERE media_item_id = ? AND action = 'deleted' "
        "ORDER BY id DESC LIMIT 1",
        (media_id,),
    ).fetchone()
    if row is None:
        return
    with conn:
        mark_for_unmonitor(
            conn,
            row["id"],
            radarr_id=snapshot.radarr_id,
            sonarr_id=snapshot.sonarr_id,
            tracked_files=snapshot.tracked_files,
        )


def _remove_bare_folders(removed: list[str], roots: list[str]) -> None:
    """Remove the folders *removed* left bare, no higher than each file's own folder."""
    try:
        remove_empty_folders(
            removed,
            allowed_roots=roots,
            boundaries={path: os.path.dirname(path) for path in removed},
        )
    # rationale: the files are gone; a folder left behind must not undo the delete.
    except Exception:
        logger.warning("media.delete_folders_failed", exc_info=True)


def _finalise_delete(
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    intent_id: int,
    username: str,
    via: str = "web",
) -> None:
    """Cleanup transaction: audit, deleted-media identity, scheduled_actions prune, row drop
    and the delete intent's completion, wrapped in BEGIN IMMEDIATE so a SQLite failure rolls
    everything back (no half-deleted row).
    """
    title = snapshot.title
    rk = snapshot.plex_rating_key or ""
    detail = f"Deleted '{title}' by {username}"
    if via != "web":
        detail += f" via {via}"
    if rk:
        detail += f" [rk:{rk}]"
    finalise_delete_in_tx(
        conn,
        snapshot,
        media_id=media_id,
        intent_id=intent_id,
        audit_detail=detail,
        actor=username,
    )
    logger.info("Deleted %s (%s) by %s", media_id, title, _sanitise_log_field(username))


@dataclass(frozen=True)
class DeletePlan:
    """What a preview showed, to hand back to `delete_confirm`."""

    ids: tuple[str, ...]
    #: The preview's digest; None when nothing was shown first, as on the web, which then has
    #: no earlier state to compare with.
    digest: str | None


@dataclass(frozen=True)
class DeletePreview:
    ids: tuple[str, ...]
    #: One entry per title: its name, year, kind and the seasons of it to delete.
    titles: list[dict[str, object]]
    bytes_freed: int
    playing_now: bool
    plex_unreadable: bool
    #: Each id that plays now, with its title.
    playing: dict[str, str]
    kept: bool
    deletion_running: bool
    #: More titles this user may delete today without entering the password again.
    allowance_left: int
    digest: str

    @property
    def plan(self) -> DeletePlan:
        return DeletePlan(ids=self.ids, digest=self.digest)


@dataclass(frozen=True)
class DeleteResult:
    id: str
    ids: list[str]
    message: str


def _require_admin(role: str) -> None:
    if role != "admin":
        raise DeleteRefused("Only an admin can delete.", status=403, error="forbidden")


def _ids(item_refs: list[str], seasons: list[str]) -> list[str]:
    return list(dict.fromkeys([*item_refs, *seasons]))


def _snapshots(
    conn: sqlite3.Connection, ids: list[str], batch: bool
) -> list[tuple[str, MediaDeleteSnapshot]]:
    """The rows to delete by id, first id first.

    Raises:
        DeleteRefused: when an id is unknown (answered as forbidden, so nobody learns which
            ids exist), kept or being deleted, or, unless *batch*, the ids are not seasons of one show.
    """
    found: list[tuple[str, MediaDeleteSnapshot]] = []
    for each in ids:
        try:
            found.append((each, snapshot_media_for_delete(conn, each)))
        except NotFound:
            raise DeleteRefused(None, status=403, error="forbidden") from None
        except Kept:
            raise _kept() from None
        except DeletionRunning:
            raise DeleteRefused(_DELETION_RUNNING_MESSAGE) from None
    if not batch:
        _check_one_show(found)
    return found


def _check_one_show(found: list[tuple[str, MediaDeleteSnapshot]]) -> None:
    first = found[0][1]
    if len(found) > 1 and (
        first.media_type == "movie"
        or not first.show_rating_key
        or any(
            other.media_type == "movie" or other.show_rating_key != first.show_rating_key
            for _, other in found[1:]
        )
    ):
        raise DeleteRefused(
            "Only seasons of the same show can be deleted together; nothing was deleted"
        )


def _playing_ids(
    conn: sqlite3.Connection, secret_key: str, found: list[tuple[str, MediaDeleteSnapshot]]
) -> tuple[dict[str, str], bool]:
    """The ids of *found* that play now, on mediaman or on Plex, each with its title, and
    whether Plex could say what plays. Nothing plays on a Plex that is not set up."""
    configured = plex_is_configured(conn)
    playing = playing_now(conn, lambda: plex_sessions(conn, secret_key) if configured else [])
    plays = {
        each: snap.title
        for each, snap in found
        if each in playing.media_ids
        or (snap.show_rating_key and snap.show_rating_key in playing.show_keys)
    }
    return plays, playing.readable


def _playing(
    conn: sqlite3.Connection, secret_key: str, found: list[tuple[str, MediaDeleteSnapshot]]
) -> tuple[str, bool] | None:
    """Why *found* waits for a second yes, and whether that is only that Plex could not say
    what plays: the first of it plays now, on mediaman or on Plex; None when nothing of it
    plays."""
    plays, readable = _playing_ids(conn, secret_key, found)
    if plays:
        return f"{next(iter(plays.values()))} is playing now. Delete it anyway?", False
    if not readable:
        return (
            f"mediaman couldn’t check whether {found[0][1].title} is playing on Plex. "
            "Delete it anyway?",
            True,
        )
    return None


def _digest(found: list[tuple[str, MediaDeleteSnapshot]]) -> str:
    """A fingerprint of the ids and file sizes of *found*, so a plan notices the state moved."""
    parts = [f"{each}:{snap.file_size_bytes or 0}:ok" for each, snap in found]
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def _digest_of_flagged(ids: list[str], statuses: dict[str, str]) -> str:
    parts = [f"{each}:0:{statuses[each]}" for each in ids]
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def _title_rows(conn: sqlite3.Connection, ids: list[str]) -> dict[str, sqlite3.Row]:
    marks = ",".join("?" * len(ids))
    return {
        row["id"]: row
        for row in conn.execute(
            "SELECT id, title, show_title, year, media_type, show_rating_key, season_number "
            f"FROM media_items WHERE id IN ({marks})",
            ids,
        )
    }


def _title_key(each: str, row: sqlite3.Row | None) -> object:
    """What names the title *each* belongs to: a movie is its own, the seasons of a show share one."""
    if row is not None and row["media_type"] != "movie" and row["show_rating_key"]:
        return ("show", row["show_rating_key"])
    return each


def _title_groups(conn: sqlite3.Connection, ids: list[str]) -> list[list[str]]:
    """*ids* grouped by title, in order."""
    rows = _title_rows(conn, ids)
    groups: dict[object, list[str]] = {}
    for each in ids:
        groups.setdefault(_title_key(each, rows.get(each)), []).append(each)
    return list(groups.values())


def _titles(conn: sqlite3.Connection, ids: list[str]) -> list[dict[str, object]]:
    """The titles *ids* make up, in order: a movie is one, and the seasons of a show are one."""
    rows = _title_rows(conn, ids)
    titles: dict[object, dict[str, object]] = {}
    for each in ids:
        row = rows.get(each)
        if row is None:
            titles[each] = {"name": "", "year": None, "kind": "movie", "seasons": []}
            continue
        is_season = row["media_type"] != "movie"
        title = titles.setdefault(
            _title_key(each, row),
            {
                "name": (row["show_title"] if is_season and row["show_title"] else row["title"]),
                "year": row["year"],
                "kind": "tv" if is_season else "movie",
                "seasons": [],
            },
        )
        seasons = title["seasons"]
        if is_season and row["season_number"] is not None and isinstance(seasons, list):
            seasons.append(row["season_number"])
    for title in titles.values():
        if isinstance(title["seasons"], list):
            title["seasons"].sort()
    return list(titles.values())


def _over_allowance(left: int, needed: int) -> DeleteRefused:
    titles = f"{needed} title" if needed == 1 else f"{needed} titles"
    deletes = f"{left} delete" if left == 1 else f"{left} deletes"
    return DeleteRefused(
        "Enter your password again to go on deleting.",
        status=403,
        error="reauth_required",
        extra={
            "reauth_required": True,
            "allowance_left": left,
            "titles_needed": needed,
            "detail": f"{titles} would use {needed} of the {deletes} left today.",
        },
    )


def _allowance_key(username: str, session_key: str | None, per_user: bool) -> str:
    if per_user:
        return username
    return hash_token(session_key) if session_key else username


def _allowance_limiter(per_user: bool) -> RateLimiter:
    return _USER_DELETES_WITHOUT_PASSWORD if per_user else _DELETES_WITHOUT_PASSWORD


def delete_preview(
    conn: sqlite3.Connection,
    item_refs: list[str],
    seasons: list[str],
    *,
    user: str,
    role: str,
    reauthed: bool,
    secret_key: str,
    session_key: str | None = None,
    per_user: bool = False,
    batch: bool = False,
) -> DeletePreview:
    """What deleting *item_refs* (and the other *seasons* of the same show) would do.

    Deletes nothing and uses none of the day's allowance, and refuses a batch with more titles
    than the allowance left unless *reauthed*.

    Raises:
        DeleteRefused: for a non-admin, an unknown id, or more titles than the day's allowance without a recent
            password.
    """
    _require_admin(role)
    ids = _ids(item_refs, seasons)
    if not ids:
        raise DeleteRefused("Nothing to delete.")
    if len(ids) > MAX_SEASONS + 1:
        raise DeleteRefused("Too many seasons in one delete; nothing was deleted")
    found: list[tuple[str, MediaDeleteSnapshot]] = []
    statuses: dict[str, str] = {}
    for each in ids:
        try:
            found.append((each, snapshot_media_for_delete(conn, each)))
            statuses[each] = "ok"
        except NotFound:
            raise DeleteRefused(None, status=403, error="forbidden") from None
        except Kept:
            statuses[each] = "kept"
        except DeletionRunning:
            statuses[each] = "running"
    if not batch and len(found) == len(ids):
        _check_one_show(found)
    kept = "kept" in statuses.values()
    running = "running" in statuses.values()
    playing: dict[str, str] = {}
    readable = True
    if found and not kept and not running:
        playing, readable = _playing_ids(conn, secret_key, found)
    titles = _titles(conn, ids)
    allowance = _allowance_limiter(per_user).remaining(_allowance_key(user, session_key, per_user))
    if not (reauthed or kept or running) and len(titles) > allowance:
        raise _over_allowance(allowance, len(titles))
    digest = _digest(found) if len(found) == len(ids) else _digest_of_flagged(ids, statuses)
    return DeletePreview(
        ids=tuple(ids),
        titles=titles,
        bytes_freed=sum(snap.file_size_bytes or 0 for _, snap in found),
        playing_now=bool(playing),
        plex_unreadable=not playing and not readable,
        playing=playing,
        kept=kept,
        deletion_running=running,
        allowance_left=allowance,
        digest=digest,
    )


def delete_confirm(
    conn: sqlite3.Connection,
    plan: DeletePlan,
    *,
    user: str,
    role: str,
    via: str,
    reauthed: bool,
    even_if_playing: bool,
    secret_key: str,
    session_key: str | None = None,
    per_user: bool = False,
    batch: bool = False,
    before: Callable[[], None] | None = None,
) -> DeleteResult:
    """Delete the items of *plan*, the first with the seasons of its show named after it.

    The request counts once against the rate limit however many titles it deletes, and each
    title counts against the deletes made without a recent password (all of them, or none,
    and none when nothing is deleted); a recent password, *reauthed*, lets it past that count. A title playing
    now, or any while Plex cannot say what plays, is deleted only with *even_if_playing*.
    *batch* lets the plan hold several titles; otherwise it is one title, or seasons of one show.
    *via* names the door the delete came through, for the log. *before* runs once every check
    has passed, and just before the first title is sent, so that whatever it spends is spent
    only on a delete that is tried.

    Raises:
        DeleteRefused: for a non-admin, a missing password, a limit, a check that failed or a
            delete the other side did not confirm; its *deleted* lists the ids already done.
    """
    _require_admin(role)
    limiter = _allowance_limiter(per_user)
    key = _allowance_key(user, session_key, per_user)
    if not plan.ids:
        raise DeleteRefused("Nothing to delete.")
    groups = _title_groups(conn, list(plan.ids))
    reserved: list[float] = []
    if not reauthed:
        needed = len(groups)
        while len(reserved) < needed and (at := limiter.reserve(key)) is not None:
            reserved.append(at)
        if len(reserved) < needed:
            left = len(reserved) + limiter.remaining(key)
            for at in reserved:
                limiter.release(key, at)
            logger.info("media.delete_needs_password user=%s", _sanitise_log_field(user))
            raise _over_allowance(left, needed)
    sent: list[str] = []
    try:
        return _delete_all(
            conn, plan, user, via, even_if_playing, secret_key, batch, sent, len(groups), before
        )
    finally:
        # Titles the delete never reached give their slot back; one that was sent keeps it.
        untouched = sum(1 for group in groups if not any(each in sent for each in group))
        for at in reserved[len(reserved) - untouched :]:
            limiter.release(key, at)


def _batch_summary(done: list[MediaDeleteSnapshot], *, by_engine: bool = False) -> str:
    """What a batch deleted, by name: the films through Radarr, the shows with their seasons
    through Sonarr; *by_engine*, without naming either."""
    films = [snap.title for snap in done if snap.media_type == "movie"]
    shows: dict[str, tuple[str, list[int]]] = {}
    for snap in done:
        if snap.media_type != "movie":
            name, seasons = shows.setdefault(snap.show_rating_key or snap.title, (snap.title, []))
            if snap.season_number is not None:
                seasons.append(snap.season_number)
    show_names = []
    for name, seasons in shows.values():
        word = "season" if len(seasons) == 1 else "seasons"
        which = f" ({word} {', '.join(str(n) for n in sorted(seasons))})" if seasons else ""
        show_names.append(f"{name}{which}")
    count = len(films) + len(shows)
    if by_engine:
        return f"Deleted {count} titles: {', '.join([*films, *show_names])}."
    if not shows:
        return f"Deleted {count} titles through Radarr: {', '.join(films)}."
    if not films:
        return f"Deleted {count} titles through Sonarr: {', '.join(show_names)}."
    return (
        f"Deleted {count} titles: {', '.join(films)} through Radarr; "
        f"{', '.join(show_names)} through Sonarr."
    )


def _delete_all(
    conn: sqlite3.Connection,
    plan: DeletePlan,
    username: str,
    via: str,
    even_if_playing: bool,
    secret_key: str,
    batch: bool,
    sent: list[str],
    titles: int,
    before: Callable[[], None] | None = None,
) -> DeleteResult:
    """Each item Radarr/Sonarr is asked to delete is added to *sent*, whatever came of it.

    A request counts once against the rate limit, and a batch once for each of its *titles*.
    With the download engine on, the engine is asked in place of Radarr/Sonarr; while it is not
    running yet nothing is deleted."""
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable as exc:
        raise DeleteRefused(arr_or_engine.STARTING, status=503, error="engine_starting") from exc
    taken: list[float] = []
    for _ in range(titles if batch else 1):
        if (at := _DELETE_LIMITER.reserve(username)) is None:
            for earlier in taken:
                _DELETE_LIMITER.release(username, earlier)
            logger.warning("media.delete_throttled user=%s", _sanitise_log_field(username))
            raise DeleteRefused(
                refusal(_DELETE_LIMITER, username), status=429, error="too_many_requests"
            )
        taken.append(at)

    found = _snapshots(conn, list(plan.ids), batch)
    if plan.digest is not None and _digest(found) != plan.digest:
        raise DeleteRefused(
            "This changed since it was shown; look at it again before deleting.",
            error="plan_changed",
        )
    if not even_if_playing and (why := _playing(conn, secret_key, found)) is not None:
        message, unreadable = why
        # "playing" stays for older clients; plex_unreadable says it is only unknown.
        extra: dict[str, object] = {"playing": True}
        if unreadable:
            extra["plex_unreadable"] = True
        raise DeleteRefused(message, error="playing", extra=extra)

    if before is not None:
        try:
            before()
        except Exception:
            # Nothing was sent, so the request's slots are not spent.
            for earlier in taken:
                _DELETE_LIMITER.release(username, earlier)
            raise
    deleted: list[str] = []
    outcome: str | DeleteRefused = ""
    for each, snapshot in found:
        try:
            if engine is not None:
                intent_id, outcome = _run_engine_delete_branch(
                    engine, snapshot, conn=conn, media_id=each, username=username, sent=sent
                )
            else:
                intent_id, outcome = _run_arr_delete_branch(
                    snapshot,
                    conn=conn,
                    media_id=each,
                    secret_key=secret_key,
                    username=username,
                    sent=sent,
                )
        except DeleteRefused as refused:
            logger.info("media.delete_refused id=%s reason=%s via=%s", each, refused.message, via)
            refused.deleted = list(deleted)
            raise
        if isinstance(outcome, DeleteRefused):
            outcome.deleted = list(deleted)
            raise outcome
        _confirm_delete_intent(conn, intent_id)
        _finalise_delete(
            snapshot, conn=conn, media_id=each, intent_id=intent_id, username=username, via=via
        )
        if engine is not None:
            _mark_for_arrs(conn, snapshot, each)
        deleted.append(each)
    if len(deleted) > 1:
        through = "" if engine is not None else " through Sonarr"
        outcome = (
            _batch_summary([snap for _, snap in found], by_engine=engine is not None)
            if batch and titles > 1
            else f"{len(deleted)} seasons of {found[0][1].title} deleted{through}"
        )
    return DeleteResult(id=plan.ids[0], ids=deleted, message=str(outcome))
