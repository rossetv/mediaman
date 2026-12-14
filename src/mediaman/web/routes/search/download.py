from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import unicodedata
from contextlib import AbstractContextManager
from typing import Literal

import requests as _requests
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from mediaman.core.audit import log_audit
from mediaman.core.time import now_utc
from mediaman.db import get_db
from mediaman.services import watch_catalog
from mediaman.services.arr import ArrConfigError, ArrError, answer_within
from mediaman.services.arr.add_outcome import movie_add_landed, series_add_landed
from mediaman.services.arr.base import ArrClient, SeasonsNotListed
from mediaman.services.arr.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.services.arr.state import add_or_remonitor_movie, is_series_already_tracked
from mediaman.services.downloads import requested
from mediaman.services.downloads.notifications import record_download_notification as _record_dn
from mediaman.services.infra import SafeHTTPError
from mediaman.services.rate_limit import RateLimiter, get_client_ip
from mediaman.web.auth._password_hash_helpers import _sanitise_log_field
from mediaman.web.auth.middleware import get_current_user
from mediaman.web.auth.password_hash import get_user_email as _get_user_email
from mediaman.web.auth.password_hash import get_user_role
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_failure
from mediaman.web.routes._ids import TMDB_ID_MAX
from mediaman.web.routes.download.confirm import drop_arr_cache
from mediaman.web.routes.search._seasons import (
    SeasonPicks,
    add_to_tracked_show,
    no_season,
    seasons_not_listed,
)

logger = logging.getLogger(__name__)


# Per-admin burst limiter: 20 downloads per minute, 200 per day.
_DOWNLOAD_ADMIN_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=200,
    key="actor",
)

# Per-IP limiter: 30 downloads per minute (covers unauthenticated / shared sessions).
_DOWNLOAD_IP_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)

# Per-process dedup window; must be in-process state to survive across requests
# in the same worker — a request-scoped or dependency-injected object would
# reset on every call and never suppress double-clicks.
# Duplicate-request suppression: block identical (username, tmdb_id, media_type, seasons)
# submissions within a short window to prevent accidental double-clicks from adding
# duplicates. The season set is included in the dedup key so a TV submission for
# seasons {1,2} does not block a follow-up submission for season {3} on the same series.
_DOWNLOAD_DEDUP_WINDOW_SECONDS = 10.0
#: How long an ask waits for Radarr or Sonarr in all, each read in it a page's time at most;
#: adding seasons to a show it tracks keeps its own.
ASK_SECONDS = 15.0
#: Refusals of the request itself that may still pass when it is sent again.
#: How long reading back whether an add that got no answer landed may take, past the ask's time.
_READ_BACK_SECONDS = (2.0, 4.0)
_PASSING_REFUSALS = frozenset({408, 425, 429})
_download_dedup: dict[tuple[str, int, str, str], float] = {}
_download_dedup_lock = threading.Lock()


def _seasons_dedup_token(
    monitored_seasons: list[int] | None,
    search_seasons: list[int] | None,
) -> str:
    """Return a stable token for the season selection. None (all seasons) and an empty list
    stay distinct, so "monitor everything" cannot collide with "monitor only season 1";
    sorting makes it order-stable.
    """
    mon = (
        "*"
        if monitored_seasons is None
        else ",".join(str(season) for season in sorted(monitored_seasons))
    )
    srch = (
        "*"
        if search_seasons is None
        else ",".join(str(season) for season in sorted(search_seasons))
    )
    return f"m={mon};s={srch}"


def _is_duplicate_download(
    username: str,
    tmdb_id: int,
    media_type: str,
    seasons_token: str = "",
) -> bool:
    """Return True if an identical request was submitted within the dedup window; stale entries
    are cleaned on each call to bound memory.
    """
    key = (username, tmdb_id, media_type, seasons_token)
    now = time.monotonic()
    with _download_dedup_lock:
        # Prune stale entries.
        stale = [
            k for k, ts in _download_dedup.items() if now - ts > _DOWNLOAD_DEDUP_WINDOW_SECONDS
        ]
        for k in stale:
            _download_dedup.pop(k, None)
        if key in _download_dedup:
            return True
        _download_dedup[key] = now
        return False


def _reset_download_dedup_for_tests() -> None:
    """Forget every recent submission, so a test can repeat one it already made."""
    with _download_dedup_lock:
        _download_dedup.clear()


def _release_download(
    username: str,
    tmdb_id: int,
    media_type: str,
    seasons_token: str = "",
) -> None:
    """Forget a dedup entry so a request that added nothing can be retried at once."""
    with _download_dedup_lock:
        _download_dedup.pop((username, tmdb_id, media_type, seasons_token), None)


class _DownloadRequest(SeasonPicks):
    """Body schema for POST /api/search/download. media_type is limited to the two handled
    values and the title to 256 chars.
    """

    media_type: Literal["movie", "tv"]
    tmdb_id: int = Field(ge=1, le=TMDB_ID_MAX)
    title: str = Field(max_length=256)

    @field_validator("title")
    @classmethod
    def _one_line(cls, title: str) -> str:
        # A line break would end the subject line of the mail sent when it arrives.
        if any(unicodedata.category(c) == "Cc" for c in title):
            raise ValueError("A title can’t hold a line break or other control character.")
        return title


def _resolve_admin_email(conn: sqlite3.Connection, admin: str) -> str | None:
    """Return the notification email for admin, or None if unset. Without an email the caller
    skips the download_notifications row: a placeholder such as the bare username once sent
    the row into a forever-retry loop in the Mailgun client.
    """
    return _get_user_email(conn, admin)


router = APIRouter()


def _check_rate_limits(admin: str, request: Request) -> JSONResponse | None:
    if not _DOWNLOAD_ADMIN_LIMITER.check(admin):
        logger.warning("search.download_throttled user=%s", _sanitise_log_field(admin))
        return respond_failure(refusal(_DOWNLOAD_ADMIN_LIMITER, admin), status=429)
    client_ip = get_client_ip(request)
    if not _DOWNLOAD_IP_LIMITER.check(client_ip):
        logger.warning("search.download_ip_throttled ip=%s", client_ip)
        return respond_failure(refusal(_DOWNLOAD_IP_LIMITER, client_ip), status=429)
    return None


def _dedup_token(body: _DownloadRequest) -> str:
    return _seasons_dedup_token(body.monitored_seasons, body.search_seasons)


def _check_dedup(admin: str, body: _DownloadRequest) -> JSONResponse | None:
    seasons_token = _dedup_token(body)
    if _is_duplicate_download(admin, body.tmdb_id, body.media_type, seasons_token):
        logger.info(
            "search.download_duplicate_suppressed user=%s tmdb=%s type=%s seasons=%s",
            _sanitise_log_field(admin),
            body.tmdb_id,
            body.media_type,
            seasons_token,
        )
        return respond_failure(
            "That request was just sent. Wait a moment before trying again.",
            status=429,
            duplicate=True,
        )
    return None


# What an Arr says of a refusal is cut to a line; a long path in it keeps its last part.
_SAID_MAX = 160
_PATH_MAX = 24
_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][^\s/\\'\"]+){2,}[/\\]?")


def _short_path(match: re.Match[str]) -> str:
    path = match.group(0)
    if len(path) <= _PATH_MAX:
        return path
    last = [part for part in re.split(r"[/\\]", path) if part][-1]
    return f"…/{last}"


def _arr_says(exc: Exception) -> str | None:
    """The Arr's own words for *exc*, short, or None when it gave none worth showing."""
    if isinstance(exc, SafeHTTPError):
        try:
            parsed = json.loads(exc.body_snippet)
        except (ValueError, TypeError):
            return None
        first = parsed[0] if isinstance(parsed, list) and parsed else parsed
        said = (
            first.get("errorMessage") or first.get("message") if isinstance(first, dict) else None
        )
    elif isinstance(exc, ArrConfigError):
        said = str(exc)
    else:
        return None
    if not isinstance(said, str) or not said.strip():
        return None
    said = _PATH_RE.sub(_short_path, " ".join(said.split()))
    return said if len(said) <= _SAID_MAX else said[: _SAID_MAX - 1].rstrip() + "…"


def _read_back_time(due: float) -> AbstractContextManager[None]:
    """What is left of an ask's time due by *due*, kept between the bounds of a read back."""
    least, most = _READ_BACK_SECONDS
    return answer_within(min(max(due - time.monotonic(), least), most))


def _unanswered(exc: Exception) -> bool:
    """Whether *exc* is no answer at all: the service could not be reached, or was too slow."""
    if isinstance(exc.__cause__, SafeHTTPError):
        exc = exc.__cause__
    return isinstance(exc, _requests.RequestException) or (
        isinstance(exc, SafeHTTPError) and exc.status_code == 0
    )


def _not_answering(service: str, status: int = 502) -> JSONResponse:
    return respond_failure(f"{service} isn’t answering right now.", status=status)


def _refused(conn: sqlite3.Connection, actor: str, service: str, exc: Exception) -> JSONResponse:
    """*service* would not take the title. An admin is told what it said; a refusal of the
    request itself (a 4xx) or of how the service is set up would come again, so it is not one
    to try again."""
    if _unanswered(exc):
        return _not_answering(service)
    # An error of our own over the Arr's answer: the answer is what it said.
    if isinstance(exc.__cause__, SafeHTTPError):
        exc = exc.__cause__
    said = _arr_says(exc) if get_user_role(conn, actor) == "admin" else None
    message = f"{service} didn’t take it" + (f": {said}" if said else ".")
    again = not isinstance(exc, ArrConfigError) and not (
        isinstance(exc, SafeHTTPError)
        and 400 <= exc.status_code < 500
        and exc.status_code not in _PASSING_REFUSALS
    )
    return respond_failure(message, status=502, **({} if again else {"retry": False}))


def _submit_movie(
    conn: sqlite3.Connection,
    secret_key: str,
    body: _DownloadRequest,
    notify_email: str | None,
    actor: str,
) -> JSONResponse:
    radarr = build_radarr_from_db(conn, secret_key)
    if not radarr:
        return respond_failure("Downloads aren’t set up for movies.", status=503)
    due = time.monotonic() + ASK_SECONDS
    try:
        with answer_within(ASK_SECONDS):
            outcome = add_or_remonitor_movie(radarr, body.tmdb_id, body.title)
        if outcome == "already_tracked":
            return respond_failure(f"'{body.title}' has already been added", status=409)
        if outcome == "bad_entry":
            return respond_failure(
                "The download service has this movie, but not in a way that can be used.",
                status=502,
            )
    except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
        # Narrow exception list: SafeHTTPError covers Radarr's non-2xx
        # responses, RequestException covers transport failures, ValueError
        # covers add_movie's own ``tmdb_id <= 0`` guard, ArrError covers
        # configuration failures (e.g. no root folder configured). A bare
        # ``except Exception`` would silently swallow programming bugs.
        with _read_back_time(due):
            landed = isinstance(exc, SafeHTTPError) and movie_add_landed(exc, radarr, body.tmdb_id)
        if not landed:
            logger.exception("Failed to add movie")
            return _refused(conn, actor, "Radarr", exc)
    try:
        with conn:
            if notify_email is not None:
                _record_dn(
                    conn,
                    email=notify_email,
                    title=body.title,
                    media_type="movie",
                    tmdb_id=body.tmdb_id,
                    service="radarr",
                    username=actor,
                )
            else:
                logger.info(
                    "search.download_notification_skipped reason=no_admin_email media=movie tmdb=%s",
                    body.tmdb_id,
                )
            log_audit(
                conn,
                body.title,
                "downloaded",
                f"Added '{body.title}' to Radarr by {actor} [tmdb:{body.tmdb_id}]",
                actor=actor,
            )
    except sqlite3.Error:
        # Radarr took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was added to Radarr but could not be recorded", body.title)
    return JSONResponse({"ok": True, "message": f"Asked for {body.title}"})


def _resolve_tvdb_id(
    sonarr: ArrClient, body: _DownloadRequest
) -> tuple[int | None, JSONResponse | None]:
    try:
        lookup = sonarr.lookup_series_by_tmdb(body.tmdb_id)
    except (SafeHTTPError, _requests.RequestException, ArrError) as exc:
        logger.exception("Sonarr lookup failed")
        if _unanswered(exc):
            return None, _not_answering("Sonarr")
        return None, respond_failure("Sonarr couldn’t look this show up.", status=502)
    if not lookup:
        return None, respond_failure("The download service doesn’t know this show.", status=404)
    tvdb_id_raw = lookup.get("tvdbId")
    if not isinstance(tvdb_id_raw, int) or tvdb_id_raw <= 0:
        return None, respond_failure("There’s no TVDB id for this show.", status=422)
    return tvdb_id_raw, None


def _submit_tv(
    conn: sqlite3.Connection,
    secret_key: str,
    body: _DownloadRequest,
    notify_email: str | None,
    actor: str,
) -> JSONResponse:
    sonarr = build_sonarr_from_db(conn, secret_key)
    if not sonarr:
        return respond_failure("Downloads aren’t set up for shows.", status=503)
    due = time.monotonic() + ASK_SECONDS

    def ask_time() -> AbstractContextManager[None]:
        """What is left of the ask's one time."""
        return answer_within(due - time.monotonic())

    with ask_time(), answer_within():
        tvdb_id, err = _resolve_tvdb_id(sonarr, body)
    if err is not None:
        return err
    assert tvdb_id is not None
    try:
        with ask_time(), answer_within():
            already_tracked = is_series_already_tracked(sonarr, tvdb_id)
    except (SafeHTTPError, _requests.RequestException, ArrError):
        # Cannot verify duplicate status — returning 503 is safer than
        # proceeding blindly and potentially creating a duplicate in Sonarr.
        logger.warning(
            "Sonarr get_series failed during duplicate check — refusing to proceed",
            exc_info=True,
        )
        return _not_answering("Sonarr", status=503)
    if already_tracked and not body.search_seasons:
        return respond_failure(
            f"'{body.title}' has already been added",
            status=409,
        )
    if already_tracked:
        try:
            return add_to_tracked_show(
                conn,
                sonarr,
                tmdb_id=body.tmdb_id,
                tvdb_id=tvdb_id,
                title=body.title,
                numbers=body.search_seasons or (),
                actor=actor,
                email=notify_email,
            )
        except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
            logger.exception("Failed to read the series")
            return _refused(conn, actor, "Sonarr", exc)
    seasons = body.to_add()
    if seasons is not None and not seasons:
        return no_season()
    try:
        with ask_time():
            if seasons is None:
                sonarr.add_series(tvdb_id, body.title)
            else:
                sonarr.add_series_with_seasons(tvdb_id, body.title, seasons)
    except SeasonsNotListed as exc:
        return seasons_not_listed(exc, seasons or [])
    except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
        with _read_back_time(due):
            landed = isinstance(exc, SafeHTTPError) and series_add_landed(exc, sonarr, tvdb_id)
        if not landed:
            logger.exception("Failed to add series")
            return _refused(conn, actor, "Sonarr", exc)
    try:
        with conn:
            if notify_email is not None:
                _record_dn(
                    conn,
                    email=notify_email,
                    title=body.title,
                    media_type="tv",
                    tmdb_id=body.tmdb_id,
                    tvdb_id=tvdb_id,
                    service="sonarr",
                    username=actor,
                )
            else:
                logger.info(
                    "search.download_notification_skipped reason=no_admin_email media=tv tmdb=%s",
                    body.tmdb_id,
                )
            log_audit(
                conn,
                body.title,
                "downloaded",
                f"Added '{body.title}' to Sonarr by {actor}",
                actor=actor,
            )
    except sqlite3.Error:
        # Sonarr took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was added to Sonarr but could not be recorded", body.title)
    return JSONResponse({"ok": True, "message": f"Asked for {body.title}"})


@router.post("/api/search/download")
def api_download(
    body: _DownloadRequest, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    rate_err = _check_rate_limits(username, request)
    if rate_err is not None:
        return rate_err

    # Duplicate-request suppression: same (username, tmdb_id, media_type, seasons)
    # within the dedup window indicates a double-click or replay.
    dedup_err = _check_dedup(username, body)
    if dedup_err is not None:
        return dedup_err

    try:
        conn = get_db()
        secret_key = request.app.state.config.secret_key
        notify_email = _resolve_admin_email(conn, username)
        if body.media_type == "movie":
            resp = _submit_movie(conn, secret_key, body, notify_email, username)
        else:
            resp = _submit_tv(conn, secret_key, body, notify_email, username)
    except BaseException:
        _release_download(username, body.tmdb_id, body.media_type, _dedup_token(body))
        raise
    if resp.status_code >= 400:
        _release_download(username, body.tmdb_id, body.media_type, _dedup_token(body))
    # A 409 says the title is on its way already: it is theirs to follow too.
    if resp.status_code < 400 or resp.status_code == 409:
        try:
            requested.record(conn, username, body.media_type, body.tmdb_id, now_utc())
        except sqlite3.Error:
            logger.exception("Who asked for '%s' could not be recorded", body.title)
    # A 409 says the Arr holds the title, which the held view may not yet show.
    if resp.status_code < 400 or resp.status_code == 409:
        watch_catalog.invalidate()
    # A failed request may have added the title too.
    drop_arr_cache()
    return resp
