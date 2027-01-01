from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Mapping
from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from mediaman.domain.downloads.notifications import has_unsent_notification, requested_tvdb_id
from mediaman.domain.engine import current
from mediaman.domain.engine.api import EngineError, Kind, Title, TitleStatus
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.item_enrichment import (
    enrich_redownload_item,
    fill_backdrop,
    tidy_summary,
)
from mediaman.domain.mail.choices import goes_to
from mediaman.domain.media_actions.requests import held_show
from mediaman.platform.crypto import (
    download_token_expired,
    generate_poll_token,
    sign_tmdb_image_url,
    site_tmdb_image_url,
    validate_download_token,
)
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.settings_reader import get_string_setting
from mediaman.shared.title_path import title_path
from mediaman.shared.title_states import ACTION_IN_LIBRARY, ACTION_QUEUED
from mediaman.web.repository.download import (
    SuggestionEnrichment,
    fetch_suggestion_enrichment,
)
from mediaman.web.routes.download._season import deleted_season, show_media_id
from mediaman.web.routes.download._tokens import is_token_used, token_account
from mediaman.web.routes.downloads_strip import library_of, library_title

# YouTube video IDs are exactly 11 URL-safe base64 characters.
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PHOTO_PATH_RE = re.compile(r"/[A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp)")

logger = logging.getLogger(__name__)

router = APIRouter()

# Rate limiter for the public download GET endpoint.
_DOWNLOAD_LIMITER_GET = RateLimiter(max_attempts=30, window_seconds=60)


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


def held_listing(
    conn: sqlite3.Connection,
    view: watch_catalog.DownloadView,
    tmdb_id: int,
    season_tvdb_id: int | None,
) -> tuple[int, int | None]:
    """The TMDB id a link for the show *tmdb_id* means, and its TVDB id: TMDB lists some shows
    twice, and the one the engine holds may be the other (``held_show``)."""
    known = season_tvdb_id or requested_tvdb_id(conn, tmdb_id)
    return held_show(conn, view, tmdb_id, known)


def read_download_state(
    mt: str, *, tmdb_id: int, season_number: int | None, tvdb_id: int | None
) -> tuple[str | None, Title | None]:
    """What the page shows for a title, or the one season asked for, and the title the engine
    tracks for it. Raises ``EngineUnavailable`` while downloads are off or starting."""
    engine = current.engine()
    kind: Kind = "movie" if mt == "movie" else "tv"
    title = engine.title_for(kind, tmdb_id=tmdb_id)
    if title is None and kind == "tv" and tvdb_id:
        title = engine.title_for("tv", tvdb_id=tvdb_id)
    if title is None:
        return None, None
    found = engine.states([title.key]).get(title.key)
    if found is None:
        return None, title
    if season_number is not None:
        season = next((s for s in found.seasons if s.number == season_number), None)
        if season is None:
            return None, title
        # Some of it stopped: the link fetches that again.
        if season.stopped:
            return None, title
        if watch_catalog.season_held(season):
            return ACTION_IN_LIBRARY, title
        return (ACTION_QUEUED if season.wanted else None), title
    if found.status is TitleStatus.IN_LIBRARY:
        return ACTION_IN_LIBRARY, title
    if found.status is TitleStatus.NOT_WANTED:
        # A show it tracks with nothing to fetch is tracked, not queued.
        return (None if kind == "movie" else "tracked"), title
    # The page shows one "on its way" view, whose progress polling fills in.
    return ACTION_QUEUED, title


def library_lists(
    conn: sqlite3.Connection,
    secret_key: str,
    mt: str,
    tmdb_id: int,
    held: Title | None,
    title: str,
) -> bool:
    """Whether the library lists the title the engine holds as *held*, by that name, else *title*."""
    movie = mt == "movie"
    return (
        library_title(
            library_of(conn, secret_key),
            "movie" if movie else "tv",
            tmdb_id,
            (held.name if held else "") or title,
            held.year if held and movie else None,
        )
        is not None
    )


def why_no_play(
    conn: sqlite3.Connection, held: Title | None, season: int | None
) -> dict[str, str] | None:
    """Why nobody can play what the engine holds of *held*, as its title's page says it."""
    if held is None:
        return None
    # Imported where used: that module's imports lead back to the download routes.
    from mediaman.web.routes.watch.title_now import held_back

    return held_back(conn, current.engine(), held.key, season)


def _resolve_download_state(
    item: dict[str, object],
    conn: sqlite3.Connection,
    tmdb_id: int | None,
    secret_key: str,
    mt: str,
    tvdb_id: int | None,
) -> bool:
    """Set what the page shows for the title; False where the engine could not be asked."""
    item["download_state"] = None
    if not tmdb_id:
        return True
    try:
        item["download_state"], held = read_download_state(
            mt,
            tmdb_id=tmdb_id,
            season_number=cast("int | None", item["season_number"]),
            tvdb_id=tvdb_id,
        )
    except EngineError:
        logger.warning("Failed to read the state of tmdb_id=%s", tmdb_id, exc_info=True)
        return False
    if item["download_state"] == ACTION_IN_LIBRARY:
        # In the library only once it holds the title, as the poll says: until then, on its way.
        title = str(item["title"])
        if not library_lists(conn, secret_key, mt, tmdb_id, held, title):
            item["download_state"] = ACTION_QUEUED
            season = cast("int | None", item["season_number"])
            item["unplayable"] = why_no_play(conn, held, season)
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
            else show_media_id(title, cast("int | None", item["season_number"]))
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
    if mt == "tv" and tmdb_id:
        view = watch_catalog.download_view()
        tmdb_id, tvdb_id = held_listing(conn, view, tmdb_id, tvdb_id)
        item["tmdb_id"] = tmdb_id
    read = _resolve_download_state(item, conn, tmdb_id, config.secret_key, mt, tvdb_id)
    if item["download_state"] is None and is_token_used(conn, token):
        item["download_state"] = "used"
        item["state_unread"] = not read

    item["notify_by_email"] = bool(item["email"]) and goes_to(conn, str(item["email"]), "ready")
    if item["download_state"] == ACTION_QUEUED and item["notify_by_email"] and tmdb_id:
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
