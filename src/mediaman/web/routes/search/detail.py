from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Annotated, Any, TypedDict

if TYPE_CHECKING:
    from mediaman.domain.acquisition.base import ArrClient

import requests as _requests
from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.acquisition.state import (
    ArrCaches,
    RadarrCaches,
    SonarrCaches,
    build_radarr_cache,
    build_sonarr_cache,
    download_state,
)
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.library import browse
from mediaman.domain.library.catalog import held_arr_view, tmdb_image_url
from mediaman.domain.library.metadata.omdb import fetch_ratings
from mediaman.domain.library.metadata.tmdb import vote_of, year_of
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.web.routes._ids import TMDB_ID_MAX

from ._enrichment import _poster_url
from .page import respond_browse_error

logger = logging.getLogger(__name__)

router = APIRouter()


def _pick_trailer(videos: list[dict[str, object]]) -> str | None:
    fallback: str | None = None
    for video in videos:
        if video.get("site") != "YouTube":
            continue
        raw_key = video.get("key")
        if not raw_key or not isinstance(raw_key, str):
            continue
        if video.get("type") == "Trailer":
            return raw_key
        if fallback is None:
            fallback = raw_key
    return fallback


class _SonarrDetail(TypedDict):
    tracked: bool
    seasons_in_library: set[int]


def _fetch_sonarr_series_detail(
    tmdb_id: int, sonarr_cache: SonarrCaches, client: ArrClient | None
) -> _SonarrDetail:
    if not client:
        return {"tracked": False, "seasons_in_library": set()}
    held = sonarr_cache.get("sonarr_series", {})
    try:
        lookup = client.lookup_series_by_tmdb(tmdb_id)
    except (_requests.RequestException, SafeHTTPError, ArrError):
        logger.warning("Sonarr lookup failed during detail fetch", exc_info=True)
        added = held.get(tmdb_id)
    else:
        tvdb_id = lookup.get("tvdbId") if lookup else None
        if not tvdb_id:
            return {"tracked": False, "seasons_in_library": set()}
        added = next((series for series in held.values() if series.get("tvdbId") == tvdb_id), None)
    if not added:
        return {"tracked": False, "seasons_in_library": set()}
    in_library: set[int] = {
        season_num
        for season in added.get("seasons", [])
        if (season.get("statistics") or {}).get("episodeFileCount", 0) > 0
        and (season_num := season.get("seasonNumber")) is not None
    }
    return {"tracked": True, "seasons_in_library": in_library}


def _extract_credits(
    data: dict[str, Any], media_type: str
) -> tuple[int | None, str | None, list[dict[str, object]]]:
    if media_type == "movie":
        runtime = data.get("runtime")
        director: str | None = next(
            (
                crew_member.get("name")
                for crew_member in (data.get("credits") or {}).get("crew", [])
                if crew_member.get("job") == "Director"
            ),
            None,
        )
    else:
        ert = data.get("episode_run_time") or []
        runtime = ert[0] if ert else None
        creators = data.get("created_by") or []
        director = creators[0].get("name") if creators else None

    cast_raw = (data.get("credits") or {}).get("cast") or []
    cast = [
        {
            "name": cast_member.get("name"),
            "character": cast_member.get("character"),
            "profile_url": tmdb_image_url(cast_member.get("profile_path"), "w185"),
        }
        for cast_member in cast_raw[:6]
    ]
    return runtime, director, cast


def _build_arr_caches(
    conn: sqlite3.Connection,
    secret_key: str,
    media_type: str,
) -> tuple[RadarrCaches, SonarrCaches, ArrClient | None]:
    if media_type == "movie":
        try:
            radarr_cache = build_radarr_cache(build_radarr_from_db(conn, secret_key))
        except (_requests.RequestException, SafeHTTPError, ArrError, sqlite3.Error):
            logger.warning("Radarr cache build failed during detail fetch", exc_info=True)
            radarr_cache = build_radarr_cache(None)
        return radarr_cache, build_sonarr_cache(None), None

    radarr_cache = build_radarr_cache(None)
    try:
        sonarr_client = build_sonarr_from_db(conn, secret_key)
        sonarr_cache = build_sonarr_cache(sonarr_client)
    except (_requests.RequestException, SafeHTTPError, ArrError, sqlite3.Error):
        logger.warning("Sonarr cache build failed during detail fetch", exc_info=True)
        sonarr_client = None
        sonarr_cache = build_sonarr_cache(None)
    return radarr_cache, sonarr_cache, sonarr_client


def _build_detail_payload(
    data: dict[str, Any],
    media_type: str,
    tmdb_id: int,
    ratings: dict[str, str],
    state: object,
) -> dict[str, object]:
    """Assemble the flat detail-card dict from already-fetched data. OMDb rating fields are
    added only when present, so the client can tell "not rated" from "rated zero".
    """
    title = data.get("title") or data.get("name") or ""
    year = year_of(data.get("release_date") or data.get("first_air_date"))

    runtime, director, cast = _extract_credits(data, media_type)
    trailer_key = _pick_trailer((data.get("videos") or {}).get("results") or [])

    out: dict[str, object] = {
        "tmdb_id": tmdb_id,
        "media_type": media_type,
        "title": title,
        "year": year,
        "tagline": data.get("tagline") or None,
        "description": data.get("overview") or "",
        "poster_url": _poster_url(data.get("poster_path")),
        "backdrop_url": tmdb_image_url(data.get("backdrop_path"), "w780"),
        "runtime": runtime,
        "genres": [g["name"] for g in data.get("genres", [])],
        "director": director,
        "cast": cast,
        "trailer_key": trailer_key,
        "rating_tmdb": vote_of(data.get("vote_average")) or None,
        "download_state": state,
    }
    if "imdb" in ratings:
        out["rating_imdb"] = ratings["imdb"]
    if "rt" in ratings:
        out["rating_rt"] = ratings["rt"]
    if "metascore" in ratings:
        out["rating_metascore"] = ratings["metascore"]
    return out


def _build_seasons_block(
    data: dict[str, Any], sonarr_info: _SonarrDetail
) -> tuple[bool, list[dict[str, object]]]:
    """Build the TV-only (sonarr_tracked, seasons) pair, dropping season zero (specials)."""
    seasons_in_lib = sonarr_info["seasons_in_library"]
    seasons = [
        {
            "season_number": season["season_number"],
            "name": season.get("name") or f"Season {season['season_number']}",
            "episode_count": season.get("episode_count", 0),
            "year": year_of(season.get("air_date")),
            "in_library": season["season_number"] in seasons_in_lib,
        }
        for season in data.get("seasons", [])
        if season.get("season_number", 0) > 0
    ]
    return sonarr_info["tracked"], seasons


def build_card(
    conn: sqlite3.Connection,
    secret_key: str,
    media_type: str,
    tmdb_id: int,
    data: dict[str, Any],
) -> dict[str, object]:
    """The detail card for TMDB's answer *data*, with its OMDb ratings and download state
    and, for a series, its seasons."""
    year = year_of(data.get("release_date") or data.get("first_air_date"))
    title = data.get("title") or data.get("name") or ""
    ratings = fetch_ratings(title, year, media_type, conn=conn, secret_key=secret_key)

    if arr_or_engine.engine_on():
        return _engine_card(data, media_type, tmdb_id, ratings)
    radarr_cache, sonarr_cache, sonarr_client = _build_arr_caches(conn, secret_key, media_type)
    caches: ArrCaches = {**radarr_cache, **sonarr_cache}
    state, _pct = download_state(media_type, tmdb_id, caches)

    out = _build_detail_payload(data, media_type, tmdb_id, ratings, state)

    if media_type == "tv":
        sonarr_info = _fetch_sonarr_series_detail(tmdb_id, sonarr_cache, sonarr_client)
        out["sonarr_tracked"], out["seasons"] = _build_seasons_block(data, sonarr_info)
    return out


def _engine_card(
    data: dict[str, Any], media_type: str, tmdb_id: int, ratings: dict[str, str]
) -> dict[str, object]:
    """``build_card`` with the engine's state of the title; none while it is starting."""
    view = held_arr_view()
    state, _pct = view.state(media_type, tmdb_id)
    out = _build_detail_payload(data, media_type, tmdb_id, ratings, state)
    if media_type == "tv":
        info: _SonarrDetail = {
            "tracked": view.sonarr_tracked(tmdb_id),
            "seasons_in_library": view.seasons_with_files(tmdb_id),
        }
        out["sonarr_tracked"], out["seasons"] = _build_seasons_block(data, info)
    return out


@router.get("/api/search/detail/{media_type}/{tmdb_id}")
def api_detail(
    media_type: str,
    tmdb_id: Annotated[int, Path(ge=1, le=TMDB_ID_MAX)],
    request: Request,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Return the expanded detail card for one TMDB movie or TV series; 400 for any media_type
    other than "movie" or "tv".
    """
    try:
        card = browse.title_detail(
            get_db(), request.app.state.config, media_type, tmdb_id, user=username
        )
    except browse.BrowseError as exc:
        if exc.code == "bad_kind":
            raise HTTPException(status_code=400, detail=exc.message) from None
        return respond_browse_error(exc)
    return JSONResponse(card)
