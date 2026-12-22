"""What each season of a show's page is, and whether the person may ask for it."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.domain.library.seasons import ShowSeasons, is_still_to_air
from mediaman.web.repository.season_requests import (
    library_seasons,
    season_standing,
    show_ids,
)


def missing_seasons(
    seasons: Sequence[Mapping[str, Any]], tmdb_seasons: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The seasons of a show only TMDB knows, beside Plex's *seasons* of it."""
    held = {s["number"] for s in seasons}
    return [
        {
            **s,
            "in_library": False,
            "selected": False,
            "key": None,
            "watched": False,
            "summary": "",
            "year": None,
        }
        for s in tmdb_seasons
        if s["number"] not in held
    ]


def season_standings(
    conn: sqlite3.Connection,
    view: catalog.DownloadView,
    username: str,
    *,
    tmdb_id: int | None,
    tvdb_id: int | None,
    title: str,
    seasons: Sequence[Mapping[str, Any]],
    air_dates: Mapping[int, str | None],
) -> tuple[dict[int, dict[str, Any]], bool, set[int]]:
    """By number, the ``status``, ``asked``, ``askable`` and ``refusal`` of each season of
    *seasons* (its ``number``, ``episode_count`` and, where Plex has it, ``key``) of the show
    *title*; whether the engine tracks the show; and which of them were evicted."""
    tracked = view.show_seasons(tmdb_id, tvdb_id, air_dates)
    engine_title = view.tracked_show(tmdb_id) if tmdb_id else None
    show = show_ids(conn, tmdb_id, tvdb_id, engine_title, title)
    numbers = {s["number"] for s in seasons}
    refused, evicted = season_standing(conn, show, numbers | (tracked.wanted if tracked else set()))
    # A season deleted lately may still be in the last scan.
    removed = {number for number, refusal in refused.items() if refusal == "removed"}
    removed |= evicted & numbers
    in_plex = library_seasons(conn, show) - removed | {s["number"] for s in seasons if s.get("key")}
    is_admin = get_user_role(conn, username) == "admin"
    answered = view.answers_for("tv")
    said: dict[int, dict[str, Any]] = {}
    for season in seasons:
        number = season["number"]
        state = tracked.states.get(number) if tracked else None
        if number in in_plex and (
            state is None or state.status in ("asked", "not_asked", "not_out")
        ):
            status: str | None = "held"
        elif state is not None:
            status = state.status
        elif not answered:
            status = None
        else:
            status = _tmdb_status(season, air_dates.get(number))
        asked = state is not None and state.asked
        refusal = None
        wanted = status in ("partly_held", "not_asked", "not_out") and not asked
        if wanted and tracked is not None:
            refusal = _refusal(tracked, refused, number, is_admin=is_admin)
        said[number] = {
            "status": status,
            "asked": asked,
            "askable": wanted and refusal is None,
            "refusal": refusal,
        }
    return said, tracked is not None, evicted


def fill_season_status(
    out: dict[str, Any],
    conn: sqlite3.Connection,
    view: catalog.DownloadView,
    username: str,
    *,
    tmdb_id: int | None,
    tvdb_id: int | None,
    tmdb_seasons: Sequence[Mapping[str, Any]] = (),
    download_url: str | None = None,
) -> None:
    """Give each season of the show *out* its status, and *out* what asks for more of them."""
    seasons: list[dict[str, Any]] = [*out["seasons"], *out["more_seasons"]]
    tmdb_id = tmdb_id or (view.tmdb_id_for_tvdb(tvdb_id) if tvdb_id else None)
    tvdb_id = tvdb_id or (view.tvdb_id(tmdb_id) if tmdb_id else None)
    said, tracked, evicted = season_standings(
        conn,
        view,
        username,
        tmdb_id=tmdb_id,
        tvdb_id=tvdb_id,
        title=out["title"],
        seasons=seasons,
        air_dates={s["number"]: s.get("air_date") for s in tmdb_seasons},
    )
    for season in seasons:
        season.update(said[season["number"]])
    # Every season of a show still tracked was evicted: it reads Download again, not
    # Already added.
    out["download_again"] = _all_evicted(tracked, seasons, evicted)
    # An engine still starting will have the states when asked for again.
    out["seasons_pending"] = view.starting
    if tmdb_id is None or engine_mode() != "on":
        return
    body = {"media_type": "tv", "tmdb_id": tmdb_id, "title": out["title"]}
    out["seasons_request"] = (
        {"url": download_url, "body": {}}
        if download_url
        else {"url": "/api/search/download", "body": body}
    )


def _tmdb_status(season: Mapping[str, Any], air_date: str | None) -> str:
    still_to_air = is_still_to_air(air_date)
    # TMDB lists an announced season with no date and no episodes.
    if still_to_air or (still_to_air is None and season["episode_count"] == 0):
        return "not_out"
    return "not_asked"


def _refusal(
    show: ShowSeasons, refused: Mapping[int, str], number: int, *, is_admin: bool
) -> str | None:
    """Why a season of a tracked show is not for this person to ask for, if it is not."""
    if number not in show.states:
        return "not_listed"
    refusal = refused.get(number)
    if refusal == "leaving" or (refusal == "removed" and not is_admin):
        return refusal
    return None


def _all_evicted(tracked: bool, seasons: Sequence[Mapping[str, Any]], evicted: set[int]) -> bool:
    """Whether the show is tracked and every season out, that is not specials, was evicted."""
    out = [s for s in seasons if s["number"] and s["status"] != "not_out"]
    return tracked and bool(evicted) and all(s["number"] in evicted for s in out)
