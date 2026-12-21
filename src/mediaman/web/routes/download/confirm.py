from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Mapping
from typing import Any, cast

import requests
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.state import (
    ArrCaches,
    RadarrCaches,
    SonarrCaches,
    build_radarr_cache,
    build_sonarr_cache,
    compute_download_state,
    season_on_disk,
)
from mediaman.domain.downloads.notifications import has_unsent_notification, requested_tvdb_id
from mediaman.domain.engine.api import Engine, EngineUnavailable, Kind, TitleStatus
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.item_enrichment import (
    enrich_redownload_item,
    fill_backdrop,
    tidy_summary,
)
from mediaman.platform.crypto import (
    download_token_expired,
    generate_poll_token,
    sign_tmdb_image_url,
    site_tmdb_image_url,
    validate_download_token,
)
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.title_path import title_path
from mediaman.shared.title_states import (
    ACTION_DOWNLOADING,
    ACTION_IN_LIBRARY,
    ACTION_PARTIAL,
    ACTION_QUEUED,
)
from mediaman.web.repository.download import (
    SuggestionEnrichment,
    fetch_suggestion_enrichment,
)
from mediaman.web.routes.download._cache_keys import _key_fingerprint
from mediaman.web.routes.download._season import deleted_season, sonarr_media_id
from mediaman.web.routes.download._tokens import (
    add_went_unanswered,
    is_token_used,
    token_account,
)
from mediaman.web.routes.downloads_strip import library_of, library_title

# YouTube video IDs are exactly 11 URL-safe base64 characters.
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PHOTO_PATH_RE = re.compile(r"/[A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp)")

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate limiter for the public download GET endpoint.
_DOWNLOAD_LIMITER_GET = RateLimiter(max_attempts=30, window_seconds=60)

# Per-service Arr-state cache.
#
# Each GET /download/{token} would otherwise issue four outbound HTTP calls
# (Radarr movies + queue, Sonarr series + queue) on every render. With
# one valid public token, an attacker driving the rate limit (30 req/min)
# would multiply that into 120 outbound requests/min/IP — effectively a
# request amplifier against the operator's home Arr boxes. Cache the
# per-service snapshot for a short window so a burst of confirm-page
# loads collapses to one set of upstream calls.
#
# TTL is 30s: long enough to absorb a confirm-page burst, short enough
# that a state change (admin adds a movie elsewhere) is reflected on the
# next click without manual refresh. The cache is process-local so
# multi-worker deploys re-fetch per worker — that is acceptable since
# the limit is per-IP per-worker as well.

_ARR_CACHE_TTL_SECONDS = 30.0
# rationale: bounded to 20 entries (2 services × up to 10 deployment variants)
# to prevent unbounded growth — while the keyspace is practically two entries
# (radarr + sonarr for one deployment's secret key), multi-tenant and test
# scenarios can accumulate keys; a hard cap is the safety net.
_ARR_CACHE_MAX_ENTRIES = 20
_ARR_CACHE_LOCK = threading.Lock()
# Per-process Arr-state TTL cache; must be in-process state to survive
# across requests in the same worker without an extra DB or network round-trip.
# Two independently-typed dicts so each getter returns a precise subtype
# without a cast or type suppression.
_RADARR_CACHE: dict[str, tuple[float, RadarrCaches]] = {}
_SONARR_CACHE: dict[str, tuple[float, SonarrCaches]] = {}
# Counts drops, so a list fetched before a drop is not stored after it.
_arr_cache_drops = 0


def drop_arr_cache() -> None:
    """Forget the Radarr and Sonarr lists: whatever asks an Arr for a title calls this, so the
    emailed page does not offer again what is already on its way.
    """
    global _arr_cache_drops
    with _ARR_CACHE_LOCK:
        _arr_cache_drops += 1
        _RADARR_CACHE.clear()
        _SONARR_CACHE.clear()


def _get_radarr_cache_cached(conn: sqlite3.Connection, secret_key: str) -> RadarrCaches:
    """Return the Radarr cache dict from a process-wide TTL cache, re-checking under the write
    lock so concurrent misses do not each fetch.
    """
    fp = _key_fingerprint(secret_key)
    now = time.monotonic()
    with _ARR_CACHE_LOCK:
        hit = _RADARR_CACHE.get(fp)
        if hit and now - hit[0] < _ARR_CACHE_TTL_SECONDS:
            return hit[1]
        drops = _arr_cache_drops
    radarr_client = build_radarr_from_db(conn, secret_key)
    cache = build_radarr_cache(radarr_client)
    with _ARR_CACHE_LOCK:
        # Double-check: another thread may have populated the cache while
        # we were fetching.  Only write if the slot is still stale.
        hit = _RADARR_CACHE.get(fp)
        if drops == _arr_cache_drops and (not hit or now - hit[0] >= _ARR_CACHE_TTL_SECONDS):
            if len(_RADARR_CACHE) >= _ARR_CACHE_MAX_ENTRIES:
                _RADARR_CACHE.clear()
            _RADARR_CACHE[fp] = (now, cache)
    return cache


def _get_sonarr_cache_cached(conn: sqlite3.Connection, secret_key: str) -> SonarrCaches:
    fp = _key_fingerprint(secret_key)
    now = time.monotonic()
    with _ARR_CACHE_LOCK:
        hit = _SONARR_CACHE.get(fp)
        if hit and now - hit[0] < _ARR_CACHE_TTL_SECONDS:
            return hit[1]
        drops = _arr_cache_drops
    sonarr_client = build_sonarr_from_db(conn, secret_key)
    cache = build_sonarr_cache(sonarr_client)
    with _ARR_CACHE_LOCK:
        # Double-check: another thread may have populated the cache while
        # we were fetching.  Only write if the slot is still stale.
        hit = _SONARR_CACHE.get(fp)
        if drops == _arr_cache_drops and (not hit or now - hit[0] >= _ARR_CACHE_TTL_SECONDS):
            if len(_SONARR_CACHE) >= _ARR_CACHE_MAX_ENTRIES:
                _SONARR_CACHE.clear()
            _SONARR_CACHE[fp] = (now, cache)
    return cache


def _reset_arr_cache_for_tests() -> None:
    drop_arr_cache()


def validate_youtube_id(s: str | None) -> str | None:
    if not s:
        return None
    return s if _YOUTUBE_ID_RE.match(s) else None


def _coerce_string_list(value: object) -> list[str]:
    """Return value as a list of plain strings, dropping anything else: a tampered DB row could
    carry nested objects or ints in genres.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _distinct(names: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for name in names:
        seen.setdefault(name.strip().casefold(), name.strip())
    return [name for name in seen.values() if name]


def _photo_url(path: object) -> str | None:
    """The photo path a stored cast entry names; None for what is no image name."""
    if not isinstance(path, str) or not _PHOTO_PATH_RE.fullmatch(path):
        return None
    return path


def _coerce_cast(value: object) -> list[dict[str, str | None]]:
    """Return value as names, characters and photos, dropping an entry with no plain-string name."""
    if not isinstance(value, list):
        return []
    members: list[dict[str, str | None]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        name, character = entry.get("name"), entry.get("character")
        if isinstance(name, str) and name:
            members.append(
                {
                    "name": name,
                    "character": character if isinstance(character, str) else "",
                    "photo_url": _photo_url(entry.get("profile_path")),
                }
            )
    return members


def _base_download_item(payload: Mapping[str, object]) -> dict[str, object]:
    return {
        "title": payload.get("title", ""),
        "media_type": payload.get("mt", ""),
        "tmdb_id": payload.get("tmdb"),
        "email": payload.get("email", ""),
        "action": payload.get("act", "download"),
        "poster_url": None,
        "backdrop_url": None,
        "year": None,
        "description": None,
        "reason": None,
        "rating": None,
        "rt_rating": None,
        "tagline": None,
        "runtime": None,
        "genres": None,
        "cast_json": None,
        "director": None,
        "trailer_key": None,
        "imdb_rating": None,
        "metascore": None,
        "genres_list": [],
        "cast_list": [],
        "season_number": None,
    }


def _build_item_from_suggestion(
    payload: Mapping[str, object], enrichment: SuggestionEnrichment
) -> dict[str, object]:
    item = _base_download_item(payload)
    item.update(
        {
            "poster_url": enrichment.poster_url,
            "year": enrichment.year,
            "description": enrichment.description,
            "reason": enrichment.reason,
            "rating": enrichment.rating,
            "rt_rating": enrichment.rt_rating,
            "tagline": enrichment.tagline,
            "runtime": enrichment.runtime,
            "genres": enrichment.genres,
            "cast_json": enrichment.cast_json,
            "director": enrichment.director,
            # Sanitisation is applied by _enrich_item_fields (always called
            # after item construction), so the raw value is stored here and
            # validated exactly once — not twice.
            "trailer_key": enrichment.trailer_key,
            "imdb_rating": enrichment.imdb_rating,
            "metascore": enrichment.metascore,
        }
    )
    return item


def _build_item_from_payload(
    payload: Mapping[str, object],
    conn: sqlite3.Connection,
    secret_key: str,
) -> dict[str, object]:
    if payload.get("act") == "redownload":
        item = _base_download_item(payload)
        enrich_redownload_item(item, conn, secret_key)
        return item
    raw_sid = payload.get("sid")
    # Older emailed links carry the id as text.
    sid = (
        raw_sid
        if isinstance(raw_sid, int)
        else int(raw_sid)
        if isinstance(raw_sid, str) and raw_sid.isascii() and raw_sid.isdigit()
        else 0
    )
    if sid:
        enrichment = fetch_suggestion_enrichment(conn, sid)
        if enrichment is not None:
            return _build_item_from_suggestion(payload, enrichment)
    # The link of a person's own pick names no stored row, so the title's own facts are
    # looked up. No reason comes with them: it would be one given for a shared pick.
    item = _base_download_item(payload)
    if payload.get("tmdb"):
        enrich_redownload_item(item, conn, secret_key)
        item["reason"] = None
    return item


def _enrich_item_fields(item: dict[str, object]) -> None:
    trailer_value = item.get("trailer_key")
    item["trailer_key"] = validate_youtube_id(
        trailer_value if isinstance(trailer_value, str) else None
    )
    genres_value = item.get("genres")
    if isinstance(genres_value, (str, bytes, bytearray)):
        try:
            item["genres_list"] = _distinct(_coerce_string_list(json.loads(genres_value)))
        except (json.JSONDecodeError, TypeError):
            item["genres_list"] = []
    cast_value = item.get("cast_json")
    if isinstance(cast_value, (str, bytes, bytearray)):
        try:
            item["cast_list"] = _coerce_cast(json.loads(cast_value))
        except (json.JSONDecodeError, TypeError):
            item["cast_list"] = []


def _own_pictures(
    item: dict[str, object], secret_key: str, expires_at: int, base_url: str
) -> str | None:
    """Point the item's poster, backdrop and cast photos at the app's own signed picture route,
    valid as long as the link, so a visitor's browser never asks TMDB; what is no TMDB picture
    is dropped. Returns the absolute address of the link's preview picture, or None with no
    usable site address.
    """
    poster, backdrop = item.get("poster_url"), item.get("backdrop_url")
    item["poster_url"] = sign_tmdb_image_url(poster, "w500", secret_key, expires_at=expires_at)
    item["backdrop_url"] = sign_tmdb_image_url(backdrop, "w1280", secret_key, expires_at=expires_at)
    for member in cast("list[dict[str, str | None]]", item["cast_list"]):
        member["photo_url"] = sign_tmdb_image_url(
            member["photo_url"], "w185", secret_key, expires_at=expires_at
        )
    return site_tmdb_image_url(
        backdrop, "w1280", secret_key, base_url, expires_at=expires_at
    ) or site_tmdb_image_url(poster, "w500", secret_key, base_url, expires_at=expires_at)


def _season_state(series: SonarrSeries, season_number: int) -> str | None:
    """Like compute_download_state for one season: None when Sonarr holds the series but is
    not set to fetch the season.
    """
    for season in series.get("seasons") or []:
        if season.get("seasonNumber") != season_number:
            continue
        if season_on_disk(season):
            return ACTION_IN_LIBRARY
        if series.get("monitored", True) and season.get("monitored"):
            return ACTION_QUEUED
    return None


def _aired_missing(series: SonarrSeries) -> bool:
    """Whether Sonarr reports an aired episode it wants and lacks; a show just added, whose
    episodes it has yet to list, counts as lacking them.
    """
    reported = False
    for season in series.get("seasons") or []:
        stats: dict[str, Any] = {**(season.get("statistics") or {})}
        if stats.get("episodeCount", 0) > stats.get("episodeFileCount", 0):
            return True
        reported = reported or any(
            stats.get(k)
            for k in ("episodeCount", "totalEpisodeCount", "previousAiring", "nextAiring")
        )
    return not reported


def read_download_state(
    conn: sqlite3.Connection,
    secret_key: str,
    mt: str,
    *,
    tmdb_id: int,
    season_number: int | None,
    tvdb_id: int | None,
) -> tuple[str | None, RadarrMovie | SonarrSeries | None]:
    """Name what the page shows for a title, or the one season asked for, with the entry the
    Arr holds for it. Raises when the Arr cannot be read; while the engine is on, it answers,
    and ``EngineUnavailable`` is raised when it cannot.
    """
    if (engine := arr_or_engine.engine_or_none()) is not None:
        return _engine_state(engine, mt, tmdb_id, season_number, tvdb_id)
    # Only build the cache for the matching service — the other
    # half is dead work and doubles the outbound load otherwise.
    # Use ``.get`` with empty defaults so a malformed upstream
    # cache (e.g. a unit test that patches ``build_radarr_cache``
    # to return ``{}``) doesn't crash the page render.
    caches: ArrCaches = {
        "radarr_movies": {},
        "radarr_queue_tmdb_ids": set(),
        "sonarr_series": {},
        "sonarr_queue_tmdb_ids": set(),
    }
    if mt == "movie":
        radarr_cache = _get_radarr_cache_cached(conn, secret_key)
        caches["radarr_movies"] = radarr_cache.get("radarr_movies", {}) or {}
        caches["radarr_queue_tmdb_ids"] = radarr_cache.get("radarr_queue_tmdb_ids") or set()
        return _shown_state(mt, tmdb_id, caches), caches["radarr_movies"].get(tmdb_id)
    sonarr_cache = _get_sonarr_cache_cached(conn, secret_key)
    caches["sonarr_series"] = sonarr_cache.get("sonarr_series", {}) or {}
    caches["sonarr_queue_tmdb_ids"] = sonarr_cache.get("sonarr_queue_tmdb_ids") or set()
    series = caches["sonarr_series"].get(tmdb_id)
    if series is None and tvdb_id:
        # Sonarr knows a show by its TVDB id, and may have no TMDB id for it.
        client = build_sonarr_from_db(conn, secret_key)
        series = client.get_series_by_tvdb(tvdb_id) if client else None
        if series is not None:
            caches["sonarr_series"] = {**caches["sonarr_series"], tmdb_id: series}
    if season_number is not None:
        return (_season_state(series, season_number) if series else None), series
    return _shown_state(mt, tmdb_id, caches), series


def _engine_state(
    engine: Engine, mt: str, tmdb_id: int, season_number: int | None, tvdb_id: int | None
) -> tuple[str | None, RadarrMovie | SonarrSeries | None]:
    """``read_download_state`` by the engine. The entry given back has only the title's name and
    year, which is all the page and the "on its way" mail read of it here."""
    kind: Kind = "movie" if mt == "movie" else "tv"
    title = engine.title_for(kind, tmdb_id=tmdb_id)
    if title is None and kind == "tv" and tvdb_id:
        title = engine.title_for("tv", tvdb_id=tvdb_id)
    if title is None:
        return None, None
    held: RadarrMovie | SonarrSeries = (
        RadarrMovie(title=title.name) if kind == "movie" else SonarrSeries(title=title.name)
    )
    if title.year is not None:
        held["year"] = title.year
    found = engine.states([title.key]).get(title.key)
    if found is None:
        return None, held
    if season_number is not None:
        season = next((s for s in found.seasons if s.number == season_number), None)
        if season is None:
            return None, held
        if watch_catalog.season_held(season):
            return ACTION_IN_LIBRARY, held
        return (ACTION_QUEUED if season.wanted else None), held
    if found.status is TitleStatus.IN_LIBRARY:
        return ACTION_IN_LIBRARY, held
    if found.status is TitleStatus.NOT_WANTED:
        # A show it tracks with nothing to fetch is tracked, not queued.
        return (None if kind == "movie" else "tracked"), held
    # The page shows one "on its way" view, whose progress polling fills in.
    return ACTION_QUEUED, held


def _shown_state(mt: str, tmdb_id: int, caches: ArrCaches) -> str | None:
    state = compute_download_state(mt, tmdb_id, caches)
    series = caches["sonarr_series"].get(tmdb_id) if mt != "movie" else None
    if (
        series is not None
        and state in (ACTION_PARTIAL, ACTION_QUEUED)
        and tmdb_id not in caches["sonarr_queue_tmdb_ids"]
    ):
        # What is not downloading is on its way only if Sonarr has something to look for.
        on_its_way = series.get("monitored", True) and _aired_missing(series)
        state = ACTION_QUEUED if on_its_way else None
    # The page shows one "on its way" view, whose progress polling fills in.
    if state in (ACTION_DOWNLOADING, ACTION_PARTIAL):
        state = ACTION_QUEUED
    # A show Sonarr holds but has nothing to fetch for has no state: say it is tracked, not queued.
    if state is None and series is not None:
        state = "tracked"
    return state


def _resolve_download_state(
    item: dict[str, object],
    conn: sqlite3.Connection,
    tmdb_id: int | None,
    secret_key: str,
    mt: str,
    tvdb_id: int | None,
) -> bool:
    """Set what the page shows for the title; False where the Arr could not be read."""
    item["download_state"] = None
    if not tmdb_id:
        return True
    try:
        item["download_state"], held = read_download_state(
            conn,
            secret_key,
            mt,
            tmdb_id=tmdb_id,
            season_number=cast("int | None", item["season_number"]),
            tvdb_id=tvdb_id,
        )
    except (requests.RequestException, SafeHTTPError, ArrError, EngineUnavailable):
        logger.warning("Failed to check Arr library status for tmdb_id=%s", tmdb_id, exc_info=True)
        return False
    if item["download_state"] == ACTION_IN_LIBRARY:
        # In the library only once it holds the title, as the poll says: until then, on its way.
        movie = mt == "movie"
        held_title = str(held.get("title") or item["title"]) if held else str(item["title"])
        year = held.get("year") if held and movie else None
        if (
            library_title(
                library_of(conn, secret_key),
                "movie" if movie else "tv",
                tmdb_id,
                held_title,
                year,
            )
            is None
        ):
            item["download_state"] = ACTION_QUEUED
    return True


def _poll_token(item: dict[str, object], tmdb_id: int | None, secret_key: str) -> str | None:
    """A short-lived token for a title on its way, so the page can ask how it goes without
    giving the polling endpoint the long-lived download token.
    """
    if item["download_state"] != ACTION_QUEUED or not tmdb_id:
        return None
    title = cast(str, item["title"])
    is_movie = item["media_type"] == "movie"
    return generate_poll_token(
        media_item_id=(
            f"radarr:{title}"
            if is_movie
            else sonarr_media_id(title, cast("int | None", item["season_number"]))
        ),
        service="radarr" if is_movie else "sonarr",
        tmdb_id=tmdb_id,
        secret_key=secret_key,
    )


def _watch_href(item: dict[str, object], kind: str, tmdb_id: int | None) -> str:
    """Where the title opens on Watch once it is there; "/" without a TMDB id."""
    if tmdb_id is None:
        return "/"
    year = item.get("year")
    return title_path(
        f"tmdb-{kind}-{tmdb_id}",
        str(item.get("title") or ""),
        year=year if isinstance(year, int) else None,
    )


@router.get("/download/{token}", response_class=HTMLResponse)
def download_page(request: Request, token: str) -> HTMLResponse:
    config = request.app.state.config
    templates = cast(Jinja2Templates, request.app.state.templates)
    conn = get_db()

    if not _DOWNLOAD_LIMITER_GET.check(get_client_ip(request)):
        limited = templates.TemplateResponse(
            request, "download.html", {"state": "limited", "item": None}
        )
        limited.status_code = 429
        limited.headers["Retry-After"] = "60"
        return limited

    def _dead_link() -> HTMLResponse:
        """Expired only where the link is genuine and its fourteen days are over; any other
        link that does not check out is a broken one."""
        state = "expired" if download_token_expired(token, config.secret_key) else "invalid"
        return templates.TemplateResponse(request, "download.html", {"state": state, "item": None})

    if len(token) > 4096:
        return templates.TemplateResponse(
            request, "download.html", {"state": "invalid", "item": None}
        )

    payload = validate_download_token(token, config.secret_key)
    if payload is None:
        return _dead_link()

    item = _build_item_from_payload(payload, conn, config.secret_key)
    item["email"] = token_account(conn, payload)[0] or ""
    _enrich_item_fields(item)
    item["description"] = tidy_summary(cast("str | None", item["description"]))
    fill_backdrop(item, conn, config.secret_key)
    preview_url = _own_pictures(
        item,
        config.secret_key,
        int(payload["exp"]),
        get_string_setting(conn, "base_url", secret_key=config.secret_key),
    )
    season = deleted_season(conn, payload)
    item["season_number"] = season.season_number if season else None

    mt = "movie" if payload.get("mt") == "movie" else "tv"
    tmdb_id_raw = payload.get("tmdb")
    tmdb_id: int | None = int(tmdb_id_raw) if isinstance(tmdb_id_raw, int) else None
    tvdb_id = season.tvdb_id if season else None
    if tvdb_id is None and mt == "tv" and tmdb_id:
        tvdb_id = requested_tvdb_id(conn, tmdb_id)
    read = _resolve_download_state(item, conn, tmdb_id, config.secret_key, mt, tvdb_id)
    if item["download_state"] is None and is_token_used(conn, token):
        item["download_state"] = "used"
        # An add that got no answer may still land, so the Arr's answer may not be the last word.
        item["arr_unread"] = not read or add_went_unanswered(conn, token)

    item["notify_by_email"] = bool(item["email"])
    if item["download_state"] == ACTION_QUEUED and item["email"] and tmdb_id:
        # The button is gone, so nobody can ask for the email any more: promise it only if asked for.
        item["notify_by_email"] = has_unsent_notification(
            conn,
            email=str(item["email"]),
            service="radarr" if mt == "movie" else "sonarr",
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            season_number=season.season_number if season else None,
        )

    return templates.TemplateResponse(
        request,
        "download.html",
        {
            "state": "confirm",
            "item": item,
            "token": token,
            "poll_token": _poll_token(item, tmdb_id, config.secret_key),
            "preview_url": preview_url,
            "watch_href": _watch_href(item, mt, tmdb_id),
        },
    )
