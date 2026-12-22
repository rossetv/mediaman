"""Asking for a title, and asking for a fresh copy of one, for the web and for Claude alike.

Both doors call the functions here, so a request through either has the same checks, the same
limits, the same audit rows and the same "requested by" note. Nothing here reads a web request:
what it needs from the app (the secret key, the caller's address) comes in as an argument.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal

import requests as _requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import ArrConfigError, ArrError
from mediaman.domain.acquisition.add_outcome import movie_add_landed, series_add_landed
from mediaman.domain.acquisition.base import ArrClient, SearchUnanswered, SeasonsNotListed
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.state import (
    _put_back_unmonitored,
    add_or_remonitor_movie,
    is_series_already_tracked,
    radarr_holds_movie,
    season_on_disk,
    sonarr_tracks_series,
)
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.notifications import record_download_notification as _record_dn
from mediaman.domain.engine.api import (
    Added,
    AddOutcome,
    Engine,
    EngineUnavailable,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.engine.config_store import list_library_settings
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions.seasons import (
    SeasonAnswer,
    SeasonPicks,
    add_to_engine_show,
    add_to_tracked_show,
    no_season,
    seasons_not_listed,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.audit import log_audit
from mediaman.shared.deadline import answer_within
from mediaman.shared.time import now_utc
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.library_api import record_redownload

logger = logging.getLogger(__name__)

# Per-person burst limiter: 20 downloads per minute, 200 per day.
DOWNLOAD_ADMIN_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=200,
    key="actor",
)

# Per-address limiter: 30 downloads per minute (covers unauthenticated / shared sessions).
DOWNLOAD_IP_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)

# Each call to an Arr is a lookup plus a remonitor or add, so a fresh copy has its own cap.
REDOWNLOAD_LIMITER = RateLimiter(
    max_attempts=20,
    window_seconds=60,
    max_per_day=200,
    key="actor",
)

# Duplicate-request suppression: identical (username, tmdb_id, media_type, seasons) submissions
# within a short window are one double-click. It is process state so it holds across requests;
# the season set is in the key, so seasons {1,2} do not block a later ask for season {3}.
_DOWNLOAD_DEDUP_WINDOW_SECONDS = 10.0
#: How long an ask waits for Radarr or Sonarr in all, each read in it a page's time at most;
#: adding seasons to a show it tracks keeps its own.
ASK_SECONDS = 15.0
#: How long reading back whether an add that got no answer landed may take, past the ask's time.
_READ_BACK_SECONDS = (2.0, 4.0)
#: Refusals of the request itself that may still pass when it is sent again.
_PASSING_REFUSALS = frozenset({408, 425, 429})
_download_dedup: dict[tuple[str, int, str, str], float] = {}
_download_dedup_lock = threading.Lock()

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

Outcome = Literal["added", "already_there", "already_requested", "refused"]


@dataclass(frozen=True)
class AddResult:
    """What became of a request for a title.

    *outcome* says it plainly: ``added`` (asked for), ``already_there`` (the service holds it),
    ``already_requested`` (the same ask was just sent) or ``refused``, with a *reason* word.
    *ok* is whether anything is here or on its way; *status* and *extra* are what the web
    answers with.
    """

    outcome: Outcome
    message: str
    ok: bool = False
    status: int = 200
    reason: str | None = None
    extra: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ItemRef:
    """The title, or the season of a show, to bring back: a movie carries *tmdb_id*, a season
    carries *tvdb_id* and *season_number*."""

    title: str = ""
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    season_number: int | None = None


@dataclass(frozen=True)
class Result:
    """What became of a request for a fresh copy: *error* is the machine word of a failure."""

    ok: bool
    message: str
    status: int = 200
    error: str | None = None


def _added(title: str) -> AddResult:
    return AddResult("added", f"Asked for {title}", ok=True)


def _no(outcome: Outcome, reason: str, message: str, status: int, **extra: object) -> AddResult:
    return AddResult(outcome, message, status=status, reason=reason, extra=extra)


def sanitise_title(title: str | None) -> str:
    """*title* with control characters dropped and cut to 256 characters."""
    if not title:
        return ""
    return _CONTROL_CHARS_RE.sub("", title).strip()[:256]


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


def check_limits(user: str, client_ip: str | None = None) -> AddResult | None:
    """The refusal for a person (and, when given, an address) over the download limits, or None."""
    if not DOWNLOAD_ADMIN_LIMITER.check(user):
        logger.warning("search.download_throttled user=%s", _sanitise_log_field(user))
        return _no("refused", "rate_limited", refusal(DOWNLOAD_ADMIN_LIMITER, user), 429)
    if client_ip is not None and not DOWNLOAD_IP_LIMITER.check(client_ip):
        logger.warning("search.download_ip_throttled ip=%s", client_ip)
        return _no("refused", "rate_limited", refusal(DOWNLOAD_IP_LIMITER, client_ip), 429)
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


def _not_answering(service: str, status: int = 502) -> AddResult:
    return _no("refused", "unanswered", f"{service} isn’t answering right now.", status)


def _refused(role: str, service: str, exc: Exception) -> AddResult:
    """*service* would not take the title. An admin is told what it said; a refusal of the
    request itself (a 4xx) or of how the service is set up would come again, so it is not one
    to try again."""
    if _unanswered(exc):
        return _not_answering(service)
    # An error of our own over the Arr's answer: the answer is what it said.
    if isinstance(exc.__cause__, SafeHTTPError):
        exc = exc.__cause__
    said = _arr_says(exc) if role == "admin" else None
    message = f"{service} didn’t take it" + (f": {said}" if said else ".")
    again = not isinstance(exc, ArrConfigError) and not (
        isinstance(exc, SafeHTTPError)
        and 400 <= exc.status_code < 500
        and exc.status_code not in _PASSING_REFUSALS
    )
    return _no("refused", "refused", message, 502, **({} if again else {"retry": False}))


def _via_note(via: str) -> str:
    """The words an audit line carries for a request that did not come through the web."""
    return "" if via == "web" else f" via {via}"


def _already_there(
    conn: sqlite3.Connection, title: str, mark: Callable[[], None] | None
) -> AddResult:
    """The answer for a title the service already holds; *mark* notes it, as sent, to the
    caller's own list."""
    if mark is not None:
        try:
            with conn:
                mark()
        except sqlite3.Error:
            logger.exception("'%s' could not be marked downloaded", title)
    return _no("already_there", "already_there", f"'{title}' has already been added", 409)


def _is_already_error(exc: SafeHTTPError, holds: Callable[[], bool]) -> bool:
    """Whether a refused add means the entry exists: Servarr answers 409 or 422, and for one
    it holds sometimes 400, which stays a failure when it does not hold it."""
    return exc.status_code in (409, 422) or (exc.status_code == 400 and holds())


def _submit_movie(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    title: str,
    tmdb_id: int,
    notify_email: str | None,
    actor: str,
    role: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    radarr = build_radarr_from_db(conn, secret_key)
    if not radarr:
        return _no("refused", "not_configured", "Downloads aren’t set up for movies.", 503)
    due = time.monotonic() + ASK_SECONDS
    try:
        with answer_within(ASK_SECONDS):
            outcome = add_or_remonitor_movie(radarr, tmdb_id, title)
        if outcome == "already_tracked":
            return _already_there(conn, title, mark)
        if outcome == "bad_entry":
            return _no(
                "refused",
                "bad_entry",
                "The download service has this movie, but not in a way that can be used.",
                502,
            )
    except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
        # Narrow exception list: SafeHTTPError covers Radarr's non-2xx responses,
        # RequestException covers transport failures, ValueError covers add_movie's own
        # ``tmdb_id <= 0`` guard, ArrError covers configuration failures. A bare
        # ``except Exception`` would silently swallow programming bugs.
        if isinstance(exc, SafeHTTPError) and _is_already_error(
            exc, lambda: radarr_holds_movie(radarr, tmdb_id)
        ):
            return _already_there(conn, title, mark)
        with _read_back_time(due):
            landed = isinstance(exc, SafeHTTPError) and movie_add_landed(exc, radarr, tmdb_id)
        if not landed:
            logger.exception("Failed to add movie")
            return _refused(role, "Radarr", exc)
    try:
        with conn:
            if mark is not None:
                mark()
            _record_dn(
                conn,
                email=notify_email or "",
                title=title,
                media_type="movie",
                tmdb_id=tmdb_id,
                service="radarr",
                username=actor,
            )
            log_audit(
                conn,
                title,
                "downloaded",
                f"Added '{title}' to Radarr by {actor}{_via_note(via)} [tmdb:{tmdb_id}]",
                actor=actor,
            )
    except sqlite3.Error:
        # Radarr took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was added to Radarr but could not be recorded", title)
    return _added(title)


def _tmdb_id_of(entry: Mapping[str, object]) -> int:
    """The entry's TMDB id; 0 where it is missing, not a whole number or not above zero."""
    try:
        return max(int(str(entry.get("tmdbId", "")).strip()), 0)
    except ValueError:
        return 0


def _resolve_tvdb_id(sonarr: ArrClient, tmdb_id: int) -> tuple[int | None, AddResult | None]:
    try:
        listed = sonarr.lookup_by_tmdb_id(tmdb_id, endpoint="/api/v3/series/lookup")
    except (SafeHTTPError, _requests.RequestException, ArrError) as exc:
        logger.exception("Sonarr lookup failed")
        if _unanswered(exc):
            return None, _not_answering("Sonarr")
        return None, _no("refused", "refused", "Sonarr couldn’t look this show up.", 502)
    # Sonarr may list other shows first: the one whose TMDB id is asked for is the one.
    # A list that names no TMDB id at all is taken as it comes, its first entry the show.
    if any(_tmdb_id_of(r) for r in listed):
        lookup = next((r for r in listed if _tmdb_id_of(r) == tmdb_id), None)
    else:
        lookup = listed[0] if listed else None
    if lookup is None:
        return None, _no(
            "refused", "not_found", "The download service doesn’t know this show.", 404
        )
    # Sonarr's lookup body is an untyped dict: the id may arrive as a string.
    try:
        tvdb_id = int(str(lookup.get("tvdbId")))
    except ValueError:
        tvdb_id = 0
    if tvdb_id <= 0:
        return None, _no("refused", "no_tvdb", "There’s no TVDB id for this show.", 422)
    return tvdb_id, None


def _from_seasons(
    answer: SeasonAnswer, mark: Callable[[], None] | None, conn: sqlite3.Connection, title: str
) -> AddResult:
    """The result of adding seasons to a show Sonarr tracks, noting it with *mark* when the
    seasons were all recorded."""
    seasons = answer.extra.get("seasons")
    results = [s["result"] for s in seasons] if isinstance(seasons, list) else []
    if not answer.ok:
        return AddResult(
            "refused", answer.message, status=answer.status, reason="seasons", extra=answer.extra
        )
    # Where a season could not be recorded, noting it would wait as long for the same lock.
    if mark is not None and "unrecorded" not in results:
        try:
            with conn:
                mark()
        except sqlite3.Error:
            logger.exception("'%s' could not be marked downloaded", title)
    outcome: Outcome = "added" if "asked" in results else "already_there"
    return AddResult(outcome, answer.message, ok=True, extra=answer.extra)


def _submit_tv(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    title: str,
    tmdb_id: int,
    picks: SeasonPicks,
    notify_email: str | None,
    actor: str,
    role: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    sonarr = build_sonarr_from_db(conn, secret_key)
    if not sonarr:
        return _no("refused", "not_configured", "Downloads aren’t set up for shows.", 503)
    due = time.monotonic() + ASK_SECONDS

    def ask_time() -> AbstractContextManager[None]:
        """What is left of the ask's one time."""
        return answer_within(due - time.monotonic())

    with ask_time(), answer_within():
        tvdb_id, err = _resolve_tvdb_id(sonarr, tmdb_id)
    if err is not None:
        return err
    assert tvdb_id is not None
    try:
        with ask_time(), answer_within():
            already_tracked = is_series_already_tracked(sonarr, tvdb_id)
    except (SafeHTTPError, _requests.RequestException, ArrError):
        # Cannot verify duplicate status — refusing is safer than proceeding blindly and
        # potentially creating a duplicate in Sonarr.
        logger.warning(
            "Sonarr get_series failed during duplicate check — refusing to proceed",
            exc_info=True,
        )
        return _not_answering("Sonarr", status=503)
    if already_tracked and not picks.search_seasons:
        return _already_there(conn, title, mark)
    if already_tracked:
        try:
            return _from_seasons(
                add_to_tracked_show(
                    conn,
                    sonarr,
                    tmdb_id=tmdb_id,
                    tvdb_id=tvdb_id,
                    title=title,
                    numbers=picks.search_seasons or (),
                    actor=actor,
                    email=notify_email,
                ),
                mark,
                conn,
                title,
            )
        except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
            logger.exception("Failed to read the series")
            return _refused(role, "Sonarr", exc)
    seasons = picks.to_add()
    if seasons is not None and not seasons:
        return _from_seasons(no_season(), None, conn, title)
    try:
        with ask_time():
            if seasons is None:
                sonarr.add_series(tvdb_id, title)
            else:
                sonarr.add_series_with_seasons(tvdb_id, title, seasons)
    except SeasonsNotListed as exc:
        return _from_seasons(seasons_not_listed(exc, seasons or []), None, conn, title)
    except (SafeHTTPError, _requests.RequestException, ValueError, ArrError) as exc:
        if isinstance(exc, SafeHTTPError) and _is_already_error(
            exc, lambda: sonarr_tracks_series(sonarr, tvdb_id)
        ):
            return _already_there(conn, title, mark)
        with _read_back_time(due):
            landed = isinstance(exc, SafeHTTPError) and series_add_landed(exc, sonarr, tvdb_id)
        if not landed:
            logger.exception("Failed to add series")
            return _refused(role, "Sonarr", exc)
    try:
        with conn:
            if mark is not None:
                mark()
            _record_dn(
                conn,
                email=notify_email or "",
                title=title,
                media_type="tv",
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                service="sonarr",
                username=actor,
            )
            log_audit(
                conn,
                title,
                "downloaded",
                f"Added '{title}' to Sonarr by {actor}{_via_note(via)}",
                actor=actor,
            )
    except sqlite3.Error:
        # Sonarr took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was added to Sonarr but could not be recorded", title)
    return _added(title)


def engine_refusal(role: str | None, exc: EngineUnavailable) -> str:
    """What a person is told while the engine cannot be asked: that it is starting, or, as it
    said, to an admin; to anyone else that downloads are not answering."""
    said = str(exc)
    if said == arr_or_engine.STARTING or role == "admin":
        return said
    return "Downloads aren’t answering right now."


def _engine_unavailable(role: str, exc: EngineUnavailable) -> AddResult:
    return _no("refused", "unanswered", engine_refusal(role, exc), 503)


def add_show_to_engine(
    conn: sqlite3.Connection,
    secret_key: str,
    engine: Engine,
    key: TitleKey,
    seasons: frozenset[int] | None,
) -> Added:
    """Have the engine add the show, to the anime library where TMDB has it as anime. With no
    anime library set up the show is added as any other show; where one is, an add the engine
    cannot do just now is refused, never quietly filed under TV."""
    if not _anime_library_set_up(conn) or not is_anime_show(conn, secret_key, key.tmdb_id):
        return engine.add_title(key, seasons)
    return engine.add_title(key, seasons, anime=True)


def _anime_library_set_up(conn: sqlite3.Connection) -> bool:
    return any(
        lib["kind"] == "anime" and lib["root_folder_id"] is not None
        for lib in list_library_settings(conn)
    )


def is_anime_show(conn: sqlite3.Connection, secret_key: str, tmdb_id: int) -> bool:
    """Whether TMDB has the show as anime: animation from Japan. False when it cannot tell."""
    try:
        client = TmdbClient.from_db(conn, secret_key, timeout=5.0, retry=False)
        details = client.details("tv", tmdb_id) if client is not None else None
    # rationale: the guess only picks the library a show goes to; it never stops the ask.
    except Exception:
        logger.warning("TMDB could not say whether show %s is anime", tmdb_id, exc_info=True)
        return False
    if not details:
        return False
    data: Mapping[str, object] = details
    genres = data.get("genres")
    names = (
        {str(g.get("name", "")).lower() for g in genres if isinstance(g, dict)}
        if isinstance(genres, list)
        else set()
    )
    origin = data.get("origin_country")
    japanese = (isinstance(origin, list) and "JP" in origin) or data.get(
        "original_language"
    ) == "ja"
    return "anime" in names or ("animation" in names and japanese)


def _ask_engine(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    kind: Literal["movie", "tv"],
    title: str,
    tmdb_id: int,
    picks: SeasonPicks,
    notify_email: str | None,
    actor: str,
    role: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult | None:
    """The engine's answer to the ask while it is on; None while the arr code answers."""
    try:
        engine = arr_or_engine.engine_or_none()
        if engine is None:
            return None
        if kind == "movie":
            return _engine_movie(conn, engine, title, tmdb_id, notify_email, actor, via, mark)
        return _engine_show(
            conn, engine, secret_key, title, tmdb_id, picks, notify_email, actor, via, mark
        )
    except EngineUnavailable as exc:
        return _engine_unavailable(role, exc)
    except UnknownTitle:
        return _no("refused", "not_found", "The download service doesn’t know this title.", 404)


def _engine_movie(
    conn: sqlite3.Connection,
    engine: Engine,
    title: str,
    tmdb_id: int,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    key = TitleKey("movie", tmdb_id)
    outcome = engine.add_title(key).outcome
    if outcome is AddOutcome.ALREADY_TRACKED:
        return _already_there(conn, title, mark)
    if outcome is AddOutcome.EVICTED:
        # Pressing Download on a film left unwanted wants it again, as Radarr's is re-monitored.
        engine.set_wanted(key, True)
    _record_engine_add(conn, title, "movie", tmdb_id, None, notify_email, actor, via, mark)
    return _added(title)


def _engine_show(
    conn: sqlite3.Connection,
    engine: Engine,
    secret_key: str,
    title: str,
    tmdb_id: int,
    picks: SeasonPicks,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
) -> AddResult:
    key = TitleKey("tv", tmdb_id)
    tracked = engine.title_for("tv", tmdb_id=tmdb_id)
    if tracked is not None and not picks.search_seasons:
        return _already_there(conn, title, mark)
    if tracked is not None:
        answer = add_to_engine_show(
            conn,
            engine,
            tmdb_id=tmdb_id,
            tvdb_id=tracked.tvdb_id,
            title=title,
            numbers=picks.search_seasons or (),
            actor=actor,
            email=notify_email,
        )
        return _from_seasons(answer, mark, conn, title)
    seasons = picks.to_add()
    if seasons is not None and not seasons:
        return _from_seasons(no_season(), None, conn, title)
    wanted = None if seasons is None else frozenset(seasons)
    try:
        added = add_show_to_engine(conn, secret_key, engine, key, wanted)
    except ValueError:
        return _no("refused", "seasons", "Some of those seasons can’t be asked for yet.", 400)
    if added.outcome is AddOutcome.ALREADY_TRACKED:
        return _already_there(conn, title, mark)
    tvdb_id = added.title.tvdb_id
    _record_engine_add(conn, title, "tv", tmdb_id, tvdb_id, notify_email, actor, via, mark)
    return _added(title)


def _added_detail(title: str, kind: str, actor: str, via: str, tmdb_id: int) -> str:
    """The audit line of an add, as an add to Radarr or Sonarr is written: who asked for what
    is read back from it."""
    if kind == "movie":
        return f"Added '{title}' to Radarr by {actor}{_via_note(via)} [tmdb:{tmdb_id}]"
    return f"Added '{title}' to Sonarr by {actor}{_via_note(via)}"


def _record_engine_add(
    conn: sqlite3.Connection,
    title: str,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    tvdb_id: int | None,
    notify_email: str | None,
    actor: str,
    via: str,
    mark: Callable[[], None] | None,
) -> None:
    """Note what the engine took, as an add to Radarr or Sonarr is noted."""
    try:
        with conn:
            if mark is not None:
                mark()
            _record_dn(
                conn,
                email=notify_email or "",
                title=title,
                media_type=kind,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                service="radarr" if kind == "movie" else "sonarr",
                username=actor,
            )
            log_audit(
                conn,
                title,
                "downloaded",
                _added_detail(title, kind, actor, via, tmdb_id),
                actor=actor,
            )
    except sqlite3.Error:
        # The engine took the add: the answer says so, whatever could be noted of it.
        logger.exception("'%s' was asked for but could not be recorded", title)


def add_title(
    conn: sqlite3.Connection,
    *,
    kind: Literal["movie", "tv"],
    tmdb_id: int,
    seasons: SeasonPicks | None,
    user: str,
    via: str,
    title: str,
    secret_key: str,
    client_ip: str | None = None,
    limited: bool = True,
    mark: Callable[[], None] | None = None,
    ask_held: bool = True,
) -> AddResult:
    """Ask Radarr (a "movie") or Sonarr (a "tv" show, or the seasons *seasons* names) for a
    title on behalf of *user*, and record it: the notification, the audit row, who asked and
    the watch catalog.

    *limited* applies the per-person limit (and the per-address one, with *client_ip*) and
    suppresses the same ask sent twice at once; a caller with limits of its own passes False.
    *mark* is called, in the transaction that records an add, to note the ask elsewhere, and
    for a title the service already held. With *ask_held* a title the service already holds
    is noted as the asker's too; a caller that answers it differently passes False.
    """
    picks = seasons or SeasonPicks()
    token = _seasons_dedup_token(picks.monitored_seasons, picks.search_seasons)
    if limited:
        if (over := check_limits(user, client_ip)) is not None:
            return over
        if _is_duplicate_download(user, tmdb_id, kind, token):
            logger.info(
                "search.download_duplicate_suppressed user=%s tmdb=%s type=%s seasons=%s",
                _sanitise_log_field(user),
                tmdb_id,
                kind,
                token,
            )
            return _no(
                "already_requested",
                "duplicate",
                "That request was just sent. Wait a moment before trying again.",
                429,
                duplicate=True,
            )
    try:
        role = get_user_role(conn, user) or "viewer"
        notify_email = get_user_email(conn, user)
        result = _ask_engine(
            conn,
            secret_key,
            kind=kind,
            title=title,
            tmdb_id=tmdb_id,
            picks=picks,
            notify_email=notify_email,
            actor=user,
            role=role,
            via=via,
            mark=mark,
        )
        if result is None and kind == "movie":
            result = _submit_movie(
                conn,
                secret_key,
                title=title,
                tmdb_id=tmdb_id,
                notify_email=notify_email,
                actor=user,
                role=role,
                via=via,
                mark=mark,
            )
        elif result is None:
            result = _submit_tv(
                conn,
                secret_key,
                title=title,
                tmdb_id=tmdb_id,
                picks=picks,
                notify_email=notify_email,
                actor=user,
                role=role,
                via=via,
                mark=mark,
            )
    except BaseException:
        if limited:
            _release_download(user, tmdb_id, kind, token)
        raise
    finally:
        # A failed request may have added the title too.
        _drop_arr_cache()
    if limited and not result.ok:
        _release_download(user, tmdb_id, kind, token)
    if result.ok or (ask_held and result.status == 409):
        try:
            requested.record_ask(conn, user, kind, tmdb_id, now_utc(), via=via)
        except sqlite3.Error:
            logger.exception("Who asked for '%s' could not be recorded", title)
    # A 409 says the title is on its way already: the held view may not yet show it.
    if result.ok or result.status == 409:
        watch_catalog.invalidate()
    return result


def _drop_arr_cache() -> None:
    # Imported here: the routes package imports this module, and this one is the routes'.
    from mediaman.web.routes.download.confirm import drop_arr_cache

    drop_arr_cache()


# --- a fresh copy of a title ---------------------------------------------------------------


class _AddRefused(Exception):
    """An Arr add call failed; wraps the HTTP error so only adds can read as duplicates."""

    def __init__(self, cause: SafeHTTPError) -> None:
        super().__init__(str(cause))
        self.cause = cause


_ARR_FAILURES = (_AddRefused, SafeHTTPError, _requests.RequestException, ArrError, ValueError)


def is_evicted_film(conn: sqlite3.Connection, tmdb_id: int | None) -> bool:
    """Whether the film *tmdb_id* was evicted for room and is not back."""
    return tmdb_id is not None and any(
        e.season_number is None and e.tmdb_id == tmdb_id
        for e in lib.evicted_titles(conn, lib.scanned_library_ids(conn), tmdb_ids=[tmdb_id])
    )


def _is_already_added(exc: SafeHTTPError) -> bool:
    """True when an add was refused because the entry exists.

    Servarr answers 409 or 422 for a duplicate, and some versions a 400 whose body says so.
    """
    if exc.status_code in (409, 422):
        return True
    return exc.status_code == 400 and "already" in exc.body_snippet.lower()


def _bad(error: str) -> Result:
    return Result(False, error, 400, error)


def _not_configured(service: str) -> Result:
    return Result(False, f"{service} isn’t set up.", 409, f"{service} is not configured")


def _arr_failure(exc: Exception, service: str, title: str) -> Result:
    if isinstance(exc, _AddRefused):
        if _is_already_added(exc.cause):
            text = f"'{title}' already exists in {service}"
            return Result(False, text, 200, text)
        exc = exc.cause
    if isinstance(exc, SeasonsNotListed):
        return Result(False, str(exc), 200, str(exc))
    # No exc_info: the traceback's last line would print the client's text raw.
    logger.error(
        "Re-download via %s failed for '%s': %s: %s",
        service,
        _sanitise_log_field(title, 256),
        type(exc).__name__,
        _sanitise_log_field(str(exc), 512),
    )
    text = "Download request failed — check service connectivity"
    return Result(False, text, 200, text)


def _redownload_audit_id(
    *, media_type: str, tmdb_id: int | None, tvdb_id: int | None, season_number: int | None = None
) -> str:
    # Imported here: that module sits in the routes package, which imports this one.
    from mediaman.web.routes.library_api._redownload_match import _redownload_audit_id as pick

    return pick(
        media_type=media_type, tmdb_id=tmdb_id, tvdb_id=tvdb_id, season_number=season_number
    )


def _redownload_movie(
    client: ArrClient,
    *,
    conn: sqlite3.Connection,
    title: str,
    tmdb_id: int,
    username: str,
    via: str,
) -> Result:
    """Re-monitor and search a movie Radarr still holds, or add it when Radarr no longer has it.

    A Library Delete leaves the movie in Radarr unmonitored, so the lookup comes first: adding
    it again would only be refused as a duplicate. Radarr errors propagate to the caller.
    """
    existing = client.get_movie_by_tmdb(tmdb_id)
    if existing is not None:
        movie_id = existing.get("id")
        if movie_id is None:
            raise ArrError("Radarr holds the movie with no usable id")
        try:
            client.remonitor_movie(int(movie_id))
        except SearchUnanswered:
            raise
        except (SafeHTTPError, _requests.RequestException, ValueError, ArrError):
            # The monitor may have landed before the search failed. A movie already
            # monitored before this request stays as it was.
            if not existing.get("monitored"):
                _put_back_unmonitored(client, int(movie_id))
            raise
        message = f"Re-monitored '{title}' in Radarr and started a search"
    else:
        try:
            client.add_movie(tmdb_id, title)
        except SafeHTTPError as exc:
            # A slow Radarr can add the movie after the request gave up waiting.
            if not movie_add_landed(exc, client, tmdb_id):
                raise _AddRefused(exc) from exc
        message = f"Added '{title}' to Radarr"
    email = get_user_email(conn, username)
    if email is None:
        logger.info(
            "Re-download recorded with no email address: the requesting admin gets no ready email"
        )
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(media_type="movie", tmdb_id=tmdb_id, tvdb_id=None),
        audit_detail=f"Re-downloaded '{title}' by {username}{_via_note(via)}",
        actor=username,
        email=email,
        title=title,
        media_type="movie",
        service="radarr",
        tmdb_id=tmdb_id,
    )
    requested.record_ask(conn, username, "movie", tmdb_id, now_utc(), via=via)
    logger.info(
        "Re-downloaded '%s' (tmdb=%s) via Radarr by %s",
        _sanitise_log_field(title, 256),
        tmdb_id,
        _sanitise_log_field(username),
    )
    return Result(True, message)


def _redownload_season(
    client: ArrClient,
    *,
    conn: sqlite3.Connection,
    title: str,
    tvdb_id: int,
    season_number: int,
    username: str,
    via: str,
) -> Result:
    """Re-monitor and search a season of a series Sonarr still holds, or add the series with
    only that season monitored when Sonarr no longer has it.

    A Library Delete leaves the series in Sonarr, so the lookup comes first. A season Sonarr
    has complete is a 409. Sonarr errors propagate to the caller.
    """
    # Imported here: the routes package imports this module.
    from mediaman.web.routes.download._season import already_there, season_name

    what = f"{season_name(season_number).lower()} of '{title}'"
    existing = client.get_series_by_tvdb(tvdb_id)
    if existing is not None:
        series_id = existing.get("id")
        if series_id is None:
            raise ArrError("Sonarr holds the series with no usable id")
        season = next(
            (s for s in existing.get("seasons") or [] if s.get("seasonNumber") == season_number),
            None,
        )
        if season is not None and season_on_disk(season):
            text = f"{already_there(season_number, title)} in Sonarr"
            return Result(False, text, 409, text)
        client.remonitor_season(int(series_id), season_number)
        message = f"Re-monitored {what} in Sonarr and started a search"
        tmdb_id = existing.get("tmdbId")
    else:
        tmdb_id = None
        try:
            tmdb_id = client.add_series_with_seasons(tvdb_id, title, [season_number]).get("tmdbId")
        except SafeHTTPError as exc:
            # A slow Sonarr can add the series after the request gave up waiting.
            if not series_add_landed(exc, client, tvdb_id):
                raise _AddRefused(exc) from exc
        message = f"Added {what} to Sonarr"
    email = get_user_email(conn, username)
    if email is None:
        logger.info(
            "Re-download recorded with no email address: the requesting admin gets no ready email"
        )
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(
            media_type="tv", tmdb_id=None, tvdb_id=tvdb_id, season_number=season_number
        ),
        audit_detail=f"Re-downloaded {what} by {username}{_via_note(via)}",
        actor=username,
        email=email,
        title=title,
        media_type="tv",
        service="sonarr",
        tvdb_id=tvdb_id,
        season_number=season_number,
    )
    # A series that landed late was not told back, nor its TMDB id.
    if isinstance(tmdb_id, int) and tmdb_id > 0:
        requested.record_ask(conn, username, "tv", tmdb_id, now_utc(), via=via)
    logger.info(
        "Re-downloaded '%s' season %s (tvdb=%s) via Sonarr by %s",
        _sanitise_log_field(title, 256),
        season_number,
        tvdb_id,
        _sanitise_log_field(username),
    )
    return Result(True, message)


def _engine_redownload(
    conn: sqlite3.Connection,
    engine: Engine,
    item_ref: ItemRef,
    *,
    title: str,
    username: str,
    role: str,
    via: str,
    secret_key: str,
) -> Result:
    """``redownload`` by the engine: a title it tracks is wanted again, one it does not is
    added."""
    tmdb_id, tvdb_id, season_number = item_ref.tmdb_id, item_ref.tvdb_id, item_ref.season_number
    try:
        if tmdb_id is not None and tvdb_id is None:
            return _engine_redownload_movie(conn, engine, title, tmdb_id, username, via)
        if tvdb_id is not None and tmdb_id is None and season_number is not None:
            return _engine_redownload_season(
                conn, engine, secret_key, title, tvdb_id, season_number, username, via
            )
    except EngineUnavailable as exc:
        return Result(False, engine_refusal(role, exc), 503, "engine_unavailable")
    except UnknownTitle:
        text = f"The download service doesn’t know '{title}'."
        return Result(False, text, 404, "not_found")
    except ValueError as exc:
        return _bad(str(exc))
    finally:
        _drop_arr_cache()
    return _bad("Provide tmdb_id for a movie, or tvdb_id and season_number for a season")


def _engine_redownload_movie(
    conn: sqlite3.Connection, engine: Engine, title: str, tmdb_id: int, username: str, via: str
) -> Result:
    key = TitleKey("movie", tmdb_id)
    if key in engine.states([key]):
        engine.set_wanted(key, True)
        message = f"Asked for '{title}' again and started a search"
    else:
        engine.add_title(key)
        message = f"Asked for '{title}'"
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(media_type="movie", tmdb_id=tmdb_id, tvdb_id=None),
        audit_detail=f"Re-downloaded '{title}' by {username}{_via_note(via)}",
        actor=username,
        email=get_user_email(conn, username),
        title=title,
        media_type="movie",
        service="radarr",
        tmdb_id=tmdb_id,
    )
    requested.record_ask(conn, username, "movie", tmdb_id, now_utc(), via=via)
    return Result(True, message)


def _show_tmdb_id(conn: sqlite3.Connection, tvdb_id: int) -> int | None:
    """The TMDB id mediaman's own rows give the show *tvdb_id*: its deletions, then its scan."""
    for sql in (
        "SELECT tmdb_id FROM deleted_media WHERE tvdb_id = ? AND tmdb_id IS NOT NULL"
        " AND media_type != 'movie' ORDER BY audit_id DESC LIMIT 1",
        "SELECT tmdb_id FROM media_items WHERE tvdb_id = ? AND tmdb_id IS NOT NULL LIMIT 1",
    ):
        row = conn.execute(sql, (tvdb_id,)).fetchone()
        if row is not None:
            return int(row[0])
    return None


def _engine_redownload_season(
    conn: sqlite3.Connection,
    engine: Engine,
    secret_key: str,
    title: str,
    tvdb_id: int,
    season_number: int,
    username: str,
    via: str,
) -> Result:
    # Imported here: the routes package imports this module.
    from mediaman.web.routes.download._season import already_there, season_name

    what = f"{season_name(season_number).lower()} of '{title}'"
    seasons = frozenset({season_number})
    tracked = engine.title_for("tv", tvdb_id=tvdb_id)
    if tracked is not None:
        key = tracked.key
        state = engine.states([key]).get(key)
        season = (
            next((s for s in state.seasons if s.number == season_number), None) if state else None
        )
        if season is not None and watch_catalog.season_held(season):
            text = already_there(season_number, title)
            return Result(False, text, 409, text)
        engine.set_wanted(key, True, seasons)
        message = f"Asked for {what} again and started a search"
    else:
        tmdb_id = _show_tmdb_id(conn, tvdb_id)
        if tmdb_id is None:
            raise UnknownTitle(f"no TMDB id is known for the show tvdb:{tvdb_id}")
        key = TitleKey("tv", tmdb_id)
        add_show_to_engine(conn, secret_key, engine, key, seasons)
        message = f"Asked for {what}"
    record_redownload(
        conn,
        audit_id=_redownload_audit_id(
            media_type="tv", tmdb_id=None, tvdb_id=tvdb_id, season_number=season_number
        ),
        audit_detail=f"Re-downloaded {what} by {username}{_via_note(via)}",
        actor=username,
        email=get_user_email(conn, username),
        title=title,
        media_type="tv",
        service="sonarr",
        tvdb_id=tvdb_id,
        season_number=season_number,
    )
    requested.record_ask(conn, username, "tv", key.tmdb_id, now_utc(), via=via)
    return Result(True, message)


def redownload(
    conn: sqlite3.Connection,
    item_ref: ItemRef,
    *,
    user: str,
    role: str,
    via: str,
    secret_key: str,
) -> Result:
    """Bring back a movie (*item_ref* with a TMDB id) or a season of a show (a TVDB id and a
    season number) for *user*. An admin brings back anything deleted; anyone else, only a film
    evicted for room."""
    if not REDOWNLOAD_LIMITER.check(user):
        logger.warning("media.redownload_throttled user=%s", _sanitise_log_field(user))
        text = refusal(REDOWNLOAD_LIMITER, user)
        return Result(False, text, 429, text)
    title = item_ref.title.strip()[:256]
    if not title:
        return _bad("No title provided")
    tmdb_id, tvdb_id, season_number = item_ref.tmdb_id, item_ref.tvdb_id, item_ref.season_number
    if role != "admin" and not is_evicted_film(conn, tmdb_id):
        return Result(False, "Only an admin can bring this back.", 403, "admins_only")

    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable as exc:
        return Result(False, engine_refusal(role, exc), 503, "engine_unavailable")
    if engine is not None:
        return _engine_redownload(
            conn,
            engine,
            item_ref,
            title=title,
            username=user,
            role=role,
            via=via,
            secret_key=secret_key,
        )

    if tmdb_id is not None and tvdb_id is None:
        radarr = build_radarr_from_db(conn, secret_key)
        if radarr is None:
            return _not_configured("Radarr")
        try:
            return _redownload_movie(
                radarr, conn=conn, title=title, tmdb_id=tmdb_id, username=user, via=via
            )
        except _ARR_FAILURES as exc:
            return _arr_failure(exc, "Radarr", title)
        finally:
            # A failed request may have added the title too.
            _drop_arr_cache()

    if tvdb_id is not None and tmdb_id is None and season_number is not None:
        sonarr = build_sonarr_from_db(conn, secret_key)
        if sonarr is None:
            return _not_configured("Sonarr")
        try:
            return _redownload_season(
                sonarr,
                conn=conn,
                title=title,
                tvdb_id=tvdb_id,
                season_number=season_number,
                username=user,
                via=via,
            )
        except _ARR_FAILURES as exc:
            return _arr_failure(exc, "Sonarr", title)
        finally:
            _drop_arr_cache()

    return _bad("Provide tmdb_id for a movie, or tvdb_id and season_number for a season")
