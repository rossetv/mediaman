"""Media delete pipeline (POST /api/media/{id}/delete).

The barrel mounts this router and re-exports _DELETE_LIMITER so tests can patch
it at the barrel.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    import sqlite3

from mediaman.domain.acquisition._room import plex_sessions
from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
from mediaman.domain.acquisition.base import ArrClient, ArrError
from mediaman.domain.acquisition.match import verify_movie, verify_season
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.platform.storage.deletion import still_on_disk, unavailable_folder
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.web.cookies import read_session_token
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
from mediaman.web.responses import respond_err, respond_ok

logger = logging.getLogger(__name__)

router = APIRouter()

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

# The most seasons of one show a single request may delete.
_MAX_SEASONS = 200


class _DeleteBody(BaseModel):
    """Optional: the other seasons of the same show to delete with this one, and a yes to delete
    a title that is playing now."""

    model_config = ConfigDict(extra="forbid")
    seasons: list[str] = Field(default_factory=list, max_length=_MAX_SEASONS)
    even_if_playing: bool = False


class _Refused(Exception):
    """A check before the Radarr/Sonarr delete failed; nothing was deleted."""

    def __init__(self, message: str, *, status: int = 409, error: str = "delete_refused") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.error = error

    def response(self) -> JSONResponse:
        return respond_err(self.error, status=self.status, message=self.message)


def _kept() -> _Refused:
    return _Refused(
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
            raise _Refused(
                missing or f"{service} has no entry for this {what}; nothing was deleted"
            ) from exc
        logger.warning("%s lookup failed before a delete: %s", service, exc)
        raise _Refused(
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
        raise _Refused(
            "This item is no longer in the library. Refresh the page.", error="not_in_library"
        ) from exc
    except DeletionRunning as exc:
        raise _Refused(_DELETION_RUNNING_MESSAGE) from exc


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


def _upstream_failed(service: str) -> JSONResponse:
    return respond_err(
        "upstream_delete_failed",
        status=502,
        message=f"{service} did not finish the delete, so it is still in the library. "
        "Press Delete again.",
    )


def _unconfirmed(message: str) -> JSONResponse:
    return respond_err("delete_unconfirmed", status=409, message=message)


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
) -> tuple[int, str | JSONResponse]:
    """Verify the movie against Radarr, then delete it with its files and an import exclusion.

    Returns (intent_id, success message) or (intent_id, error response).

    Raises:
        _Refused: when a check failed before anything was deleted.
    """
    title = snapshot.title
    tmdb_id = snapshot.tmdb_id
    if not tmdb_id:
        raise _Refused("Plex has no TMDB id for this movie; nothing was deleted")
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
        raise _Refused(missing)
    match = verify_movie(entry, tmdb_id=tmdb_id, tracked_files=snapshot.tracked_files)
    if not match.ok:
        raise _Refused(match.reason)
    if any(
        verify_movie(entry, tmdb_id=tmdb_id, tracked_files=other).ok
        for other in tracked_files_of_same_title(conn, media_id, tmdb_id=tmdb_id)
    ):
        raise _Refused(_SECOND_ITEM_MESSAGE.format(entry="Radarr movie", service="Radarr"))
    # Radarr's deleteFiles removes the whole movie folder.
    folders = _local_folders(_tracked_paths(snapshot), entry.get("path"), 1)
    if not folders:
        raise _Refused(
            "mediaman could not find Radarr’s folder among this movie’s files; nothing was deleted"
        )
    if other_item_uses_paths(conn, media_id, folders=folders):
        raise _Refused("Another library item uses files in this folder; nothing was deleted")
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
) -> tuple[int, str | JSONResponse]:
    """Verify the season against Sonarr, delete its files and unmonitor it.

    The show stays in Sonarr: removing it would drop its future seasons and
    any file Sonarr holds outside this season. A failure after the season
    files were removed keeps the DB row: Sonarr did not confirm the whole
    delete. Deleting again then finds no files in Sonarr, so it only
    unmonitors the season and books the delete.

    Raises:
        _Refused: when a check failed before anything was deleted.
    """
    title = snapshot.title
    tvdb_id = snapshot.tvdb_id
    season_num = snapshot.season_number
    if not tvdb_id:
        raise _Refused("Plex has no TVDB id for this show; nothing was deleted")
    if season_num is None:
        raise _Refused("mediaman does not know this season’s number; nothing was deleted")
    sonarr_id = snapshot.sonarr_id
    series: SonarrSeries | None
    if sonarr_id:
        series = _lookup("Sonarr", "show", lambda: client.get_series_by_id(sonarr_id))
    else:
        series = _lookup("Sonarr", "show", lambda: client.get_series_by_tvdb(tvdb_id))
    sid = series.get("id") if series else None
    if not series or not isinstance(sid, int):
        raise _Refused("Sonarr has no entry for this show; nothing was deleted")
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
        raise _Refused(match.reason)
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
        raise _Refused(_SECOND_ITEM_MESSAGE.format(entry="Sonarr season", service="Sonarr"))
    verified_ids = {
        ef["id"]
        for ef in episode_files
        if ef.get("seasonNumber") == season_num and isinstance(ef.get("id"), int)
    }
    tracked_paths = _tracked_paths(snapshot)
    if other_item_uses_paths(conn, media_id, files=tracked_paths):
        raise _Refused("Another library item uses files of this season; nothing was deleted")
    if finishing and _season_files_may_remain(
        tracked_paths, series.get("path"), read_delete_allowed_roots_setting(conn)
    ):
        raise _Refused(_SONARR_NO_FILES_BUT_ON_DISK_MESSAGE)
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
) -> tuple[int, str | JSONResponse]:
    """Delete the item through Radarr (movie) or Sonarr (season).

    *media_id* joins *sent* once its delete-intent is written, before the delete is asked
    for, so an error that follows still leaves it counted.

    Returns (intent_id, success message) or (intent_id, error response).

    Raises:
        _Refused: when a check failed before anything was deleted.
    """
    # Late import: the barrel re-exports build_radarr_from_db /
    # build_sonarr_from_db and tests patch those names at the barrel module
    # path. A top-level ``from ...library_api import …`` here would create a
    # circular import (barrel → delete → barrel), so we look them up at call
    # time via the fully-loaded barrel.
    from mediaman.web.routes.library_api import build_radarr_from_db, build_sonarr_from_db

    if snapshot.media_type == "movie":
        client = build_radarr_from_db(conn, secret_key)
        if client is None:
            raise _Refused("Radarr is not set up, so mediaman cannot delete this movie")
        return _delete_movie(
            client, snapshot, conn=conn, media_id=media_id, username=username, sent=sent
        )
    sonarr_client = build_sonarr_from_db(conn, secret_key)
    if sonarr_client is None:
        raise _Refused("Sonarr is not set up, so mediaman cannot delete this season")
    return _delete_season(
        sonarr_client, snapshot, conn=conn, media_id=media_id, username=username, sent=sent
    )


def _finalise_delete(
    snapshot: MediaDeleteSnapshot,
    *,
    conn: sqlite3.Connection,
    media_id: str,
    intent_id: int,
    username: str,
) -> None:
    """Cleanup transaction: audit, deleted-media identity, scheduled_actions prune, row drop
    and the delete intent's completion, wrapped in BEGIN IMMEDIATE so a SQLite failure rolls
    everything back (no half-deleted row).
    """
    title = snapshot.title
    rk = snapshot.plex_rating_key or ""
    detail = f"Deleted '{title}' by {username}"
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


def _reserve_delete(
    conn: sqlite3.Connection, session_token: str | None, username: str
) -> tuple[str, float] | bool:
    """Count this request against the deletes a session makes without a recent password.

    True when a password entered lately lets it delete uncounted; False once the day's deletes
    are made; else what to hand `_DELETES_WITHOUT_PASSWORD.release` should it delete nothing.
    """
    if has_recent_reauth(conn, session_token, username):
        return True
    key = hash_token(session_token) if session_token else username
    reserved_at = _DELETES_WITHOUT_PASSWORD.reserve(key)
    return False if reserved_at is None else (key, reserved_at)


def _snapshots(
    conn: sqlite3.Connection, media_id: str, seasons: list[str]
) -> list[tuple[str, MediaDeleteSnapshot]] | JSONResponse:
    """The rows to delete by id, *media_id* first; an error answer when any may not be deleted.

    An unknown id is answered as forbidden, so the endpoint tells nobody which ids exist.
    """
    ids = [media_id, *dict.fromkeys(s for s in seasons if s != media_id)]
    found: list[tuple[str, MediaDeleteSnapshot]] = []
    for each in ids:
        try:
            found.append((each, snapshot_media_for_delete(conn, each)))
        except NotFound:
            return respond_err("forbidden", status=403)
        except Kept:
            return _kept().response()
        except DeletionRunning:
            return respond_err("delete_refused", status=409, message=_DELETION_RUNNING_MESSAGE)
    first = found[0][1]
    if len(found) > 1 and (
        first.media_type == "movie"
        or not first.show_rating_key
        or any(
            other.media_type == "movie" or other.show_rating_key != first.show_rating_key
            for _, other in found[1:]
        )
    ):
        return _Refused(
            "Only seasons of the same show can be deleted together; nothing was deleted"
        ).response()
    return found


def _playing(
    conn: sqlite3.Connection, secret_key: str, found: list[tuple[str, MediaDeleteSnapshot]]
) -> tuple[str, bool] | None:
    """Why *found* waits for a second yes, and whether that is only that Plex could not say
    what plays: the first of it plays now, on mediaman or on Plex; None when nothing of it
    plays. Nothing plays on a Plex that is not set up."""
    configured = plex_is_configured(conn)
    playing = playing_now(conn, lambda: plex_sessions(conn, secret_key) if configured else [])
    plays = next(
        (
            snap
            for each, snap in found
            if each in playing.media_ids
            or (snap.show_rating_key and snap.show_rating_key in playing.show_keys)
        ),
        None,
    )
    if plays is not None:
        return f"{plays.title} is playing now. Delete it anyway?", False
    if not playing.readable:
        return (
            f"mediaman couldn’t check whether {found[0][1].title} is playing on Plex. "
            "Delete it anyway?",
            True,
        )
    return None


def _with_deleted(response: JSONResponse, deleted: list[str]) -> JSONResponse:
    """*response* with the ids already deleted by this request added, when there are any."""
    if not deleted:
        return response
    body = json.loads(bytes(response.body))
    body["deleted"] = deleted
    return JSONResponse(body, status_code=response.status_code)


@router.post("/api/media/{media_id}/delete")
def api_media_delete(
    media_id: str,
    request: Request,
    body: _DeleteBody | None = None,
    username: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> JSONResponse:
    """Delete a media item via Radarr/Sonarr; with ``seasons``, other seasons of its show too.

    The request counts once against the limits however many seasons it deletes, and against
    the deletes made without a recent password only when it deletes something. A title playing
    now, or any while Plex cannot say what plays, is deleted only with ``even_if_playing``. Each item goes through the same
    two-phase, three-transaction layout, deliberately split:

    1. Snapshot transaction: read the media row and capture identifiers, then release the
      lock.
    2. External Arr calls with no DB transaction held, since a seconds-long round-trip would
      block every other SQLite writer. The live Radarr/Sonarr entry is checked strictly
      against the files Plex reports, the keep is checked again, and only then is the
      delete sent. Any failed check answers 409 with nothing written. A delete-intent row
      is persisted before the delete so a crash between it and the cleanup can be
      reconciled.
    3. Cleanup transaction: audit row and deleted-media identity, prune scheduled_actions,
      drop the media_items row, mark the intent complete.

    Items are deleted in turn; a failure stops the rest and its answer lists the ids
    already deleted.
    """
    body = body or _DeleteBody()
    conn = get_db()
    reserved = _reserve_delete(conn, session_token, username)
    if reserved is False:
        logger.info("media.delete_needs_password user=%s", _sanitise_log_field(username))
        return respond_err(
            "reauth_required",
            status=403,
            message="Enter your password again to go on deleting.",
            reauth_required=True,
        )
    sent: list[str] = []
    try:
        return _delete_all(media_id, body, request, conn, username, sent)
    finally:
        if not sent and isinstance(reserved, tuple):
            _DELETES_WITHOUT_PASSWORD.release(*reserved)


def _delete_all(
    media_id: str,
    body: _DeleteBody,
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    sent: list[str],
) -> JSONResponse:
    """Delete *media_id* and the seasons *body* names with it; the answer to the request.

    Each item Radarr/Sonarr is asked to delete is added to *sent*, whatever came of it.
    """
    if not _DELETE_LIMITER.check(username):
        logger.warning("media.delete_throttled user=%s", _sanitise_log_field(username))
        return respond_err(
            "too_many_requests", status=429, message=refusal(_DELETE_LIMITER, username)
        )

    found = _snapshots(conn, media_id, body.seasons)
    if isinstance(found, JSONResponse):
        return found
    secret_key = request.app.state.config.secret_key
    if not body.even_if_playing and (why := _playing(conn, secret_key, found)) is not None:
        message, unreadable = why
        # "playing" stays for older clients; plex_unreadable says it is only unknown.
        extra = {"plex_unreadable": True} if unreadable else {}
        return respond_err("playing", status=409, message=message, playing=True, **extra)

    deleted: list[str] = []
    outcome: str | JSONResponse = ""
    for each, snapshot in found:
        try:
            intent_id, outcome = _run_arr_delete_branch(
                snapshot,
                conn=conn,
                media_id=each,
                secret_key=secret_key,
                username=username,
                sent=sent,
            )
        except _Refused as refused:
            logger.info("media.delete_refused id=%s reason=%s", each, refused.message)
            return _with_deleted(refused.response(), deleted)
        if isinstance(outcome, JSONResponse):
            return _with_deleted(outcome, deleted)
        _confirm_delete_intent(conn, intent_id)
        _finalise_delete(snapshot, conn=conn, media_id=each, intent_id=intent_id, username=username)
        deleted.append(each)
    if len(deleted) > 1:
        outcome = f"{len(deleted)} seasons of {found[0][1].title} deleted through Sonarr"
    return respond_ok({"id": media_id, "ids": deleted, "message": outcome})
