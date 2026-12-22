from __future__ import annotations

import logging
import sqlite3
from typing import Annotated, Any, TypedDict

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.library import browse
from mediaman.domain.library.catalog import held_arr_view, tmdb_image_url
from mediaman.domain.library.metadata.omdb import fetch_ratings
from mediaman.domain.library.metadata.tmdb import vote_of, year_of
from mediaman.platform.db import get_db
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


class _ShowDetail(TypedDict):
    tracked: bool
    seasons_in_library: set[int]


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
    data: dict[str, Any], show: _ShowDetail
) -> tuple[bool, list[dict[str, object]]]:
    """Build the TV-only (sonarr_tracked, seasons) pair, dropping season zero (specials)."""
    seasons_in_lib = show["seasons_in_library"]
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
    return show["tracked"], seasons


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

    view = held_arr_view()
    state, _pct = view.state(media_type, tmdb_id)
    out = _build_detail_payload(data, media_type, tmdb_id, ratings, state)
    if media_type == "tv":
        show: _ShowDetail = {
            "tracked": view.sonarr_tracked(tmdb_id),
            "seasons_in_library": view.seasons_with_files(tmdb_id),
        }
        out["sonarr_tracked"], out["seasons"] = _build_seasons_block(data, show)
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
