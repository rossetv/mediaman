"""What each season of a show is, whether the person may ask for it, and what asks."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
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

# A season numbered this or later is a year.
_FIRST_YEAR = 1900


def beside(
    here: Collection[int], tmdb_seasons: Iterable[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """TMDB's seasons that may stand in one list with those *here*. Of a show numbered by the
    year here and by the season at TMDB, its specials alone: the rest are the same episodes."""
    listed = list(tmdb_seasons)
    by_year = any(n >= _FIRST_YEAR for n in here)
    if by_year and all(s["number"] < _FIRST_YEAR for s in listed):
        return [s for s in listed if not s["number"]]
    return listed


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
        for s in beside(held, tmdb_seasons)
        if s["number"] not in held
    ]


def seasons_shown(title: Mapping[str, Any], now: Mapping[str, Any]) -> int | None:
    """How many seasons the page of *title* lists beside its specials, with those only *now*
    knows; what was said of it where it lists none."""
    listed = (*title["seasons"], *title["more_seasons"], *now["seasons"])
    return len({s["number"] for s in listed if s["number"]}) or title["season_count"]


def seasons_on_card(seasons: Collection[int], tmdb_id: int | None) -> int:
    """``seasons_shown`` for the card of a show with *seasons*, by what TMDB was last heard to
    list."""
    held = catalog.held_details("tv", tmdb_id) if tmdb_id else None
    listed = beside(seasons, (held or {}).get("tmdb_seasons", ()))
    return len({n for n in seasons if n} | {s["number"] for s in listed if s["number"]})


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
) -> dict[int, dict[str, Any]]:
    """By number, the ``status``, ``asked``, ``askable`` and ``refusal`` of each season of
    *seasons* (its ``number``, ``episode_count`` and, where Plex has it, ``key``) of the show
    *title*."""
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
            refusal = _refusal(tracked, refused, number)
        said[number] = {
            "status": status,
            "asked": asked,
            # An admin may bring back what one deleted, and is told that it was.
            # With no id at all, there is nothing a press could send.
            "askable": wanted
            and bool(tmdb_id or tvdb_id)
            and (refusal is None or (refusal == "removed" and is_admin)),
            "refusal": refusal,
        }
    return said


def fill_seasons_request(
    out: dict[str, Any],
    view: catalog.DownloadView,
    *,
    tmdb_id: int | None,
    tvdb_id: int | None,
    download_url: str | None = None,
) -> None:
    """Give the show *out* what asks for more of its seasons."""
    tmdb_id = tmdb_id or (view.tmdb_id_for_tvdb(tvdb_id) if tvdb_id else None)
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


def _refusal(show: ShowSeasons, refused: Mapping[int, str], number: int) -> str | None:
    """Why a season of a tracked show is not for everyone to ask for, if it is not."""
    if number not in show.states:
        return "not_listed"
    refusal = refused.get(number)
    return refusal if refusal in ("leaving", "removed") else None
