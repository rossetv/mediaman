"""How one title and each of its seasons stand, the `now` that its page, a card's preview and
the TV read again while it may change, and the episodes of a season that are not there.

Made from the list of downloads built for everybody, the engine's states and mediaman's own
rows. It asks neither Plex nor TMDB.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_email, get_user_role
from mediaman.domain.downloads import titles
from mediaman.domain.downloads.card_words import date_words
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EpisodeRef,
    EpisodeState,
    Title,
    TitleKey,
)
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.line import scan_zone
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import PlexError, PlexItemNotFound
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.library.seasons import is_still_to_air
from mediaman.domain.media_actions import lost
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.platform.storage import disk_cache
from mediaman.shared.time import now_utc
from mediaman.shared.title_states import unplayed_words
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.season_requests import library_seasons, show_ids
from mediaman.web.repository.watch_progress import kept_place
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.downloads_strip import library_of
from mediaman.web.routes.search.download import respond
from mediaman.web.routes.watch import all_titles
from mediaman.web.routes.watch.catalog_api import (
    REF_RE,
    _recommended,
    has_notice,
    mail_of,
    season_in_plex,
)
from mediaman.web.routes.watch.pages import held_show_tmdb_id, open_plex
from mediaman.web.routes.watch.title_admin import _running_engine, tracked_title
from mediaman.web.routes.watch.title_seasons import beside, season_standings

router = APIRouter()

#: How long a film's day is still said after it came out.
_LATELY = timedelta(days=60)

# A page reads it every 5 s while something of the title moves: 12 a minute a tab.
_NOW_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")
_FIND_LIMITER = RateLimiter(max_attempts=40, window_seconds=60, key="actor")
_MOST_FOUND = 7
_LOST = "Its file can’t be found, so it can’t be played just now."
# No disk is named: whoever reads it may know of none.
_AWAY = "This can’t be played right now. It may come back by itself."
_AWAY_AGAIN = "This can’t be played right now. It may come back by itself, or you can get it again."

# What is told of a season on its way.
_PART = (
    "state", "wait", "percent", "minutes", "left", "several", "looking", "told", "day", "stuck", "making",
    "replacing",
)  # fmt: skip
# A season's status where something brings it and none of it is there.
_PART_STATUS = {
    "downloading": "downloading",
    "almost_ready": "downloading",
    "needs_attention": "needs_attention",
    "waiting_for_space": "waiting_for_space",
    "paused": "queued",
    "queued": "queued",
    "searching": "asked",
    "stuck": "asked",
    "given_up": "asked",
    "coming": "not_out",
}


@dataclass(frozen=True)
class _Title:
    """The title a ref names."""

    kind: Literal["movie", "tv"]
    tmdb_id: int | None
    tvdb_id: int | None
    #: The ref itself where it is a library title's.
    library_ref: str | None
    name: str
    engine: Engine | None
    tracked: Title | None

    @property
    def key(self) -> str:
        """Its row in the list of downloads; none without a TMDB id."""
        return f"{self.kind}-{self.tmdb_id}" if self.tmdb_id else ""


def _title(conn: sqlite3.Connection, username: str, ref: str) -> _Title | str | None:
    """The title *ref* names; the ref to follow instead, of an evicted film's library ref;
    None for one that is not there, or a pick that is not this person's."""
    if not REF_RE.fullmatch(ref):
        return None
    kind, _, rest = ref.partition("-")
    media: Literal["movie", "tv"]
    tmdb_id: int | None
    tvdb_id: int | None = None
    library_ref: str | None = None
    name = ""
    if kind == "movie":
        movie = lib.find_movie(conn, lib.scanned_library_ids(conn), rest)
        if movie is None:
            evicted = lib.evicted_film(conn, rest)
            return evicted[0] if evicted else None
        media, tmdb_id, library_ref, name = "movie", movie.tmdb_id, ref, movie.title
    elif kind == "show":
        show = lib.find_show(conn, lib.scanned_library_ids(conn), rest)
        if show is None:
            return None
        media, tmdb_id, tvdb_id = "tv", held_show_tmdb_id(conn, show), show.tvdb_id
        library_ref, name = ref, show.title
    elif kind == "tmdb":
        which, _, number = rest.partition("-")
        media, tmdb_id = "movie" if which == "movie" else "tv", int(number)
    else:
        rec = _recommended(conn, username, kind, rest)
        if rec is None or rec.media_type not in ("movie", "tv") or not rec.tmdb_id:
            return None
        media, tmdb_id = "movie" if rec.media_type == "movie" else "tv", rec.tmdb_id
    engine = _running_engine()
    tracked = None
    if engine is not None:
        try:
            if library_ref:
                tracked = tracked_title(conn, engine, library_ref)
            elif tmdb_id:
                tracked = engine.title_for(media, tmdb_id=tmdb_id)
        except (EngineError, sqlite3.Error):
            engine = None
    if tracked is not None:
        # The list and the engine's states go by the engine's own ids.
        tmdb_id, tvdb_id = tracked.key.tmdb_id, tvdb_id or tracked.tvdb_id
        name = name or tracked.name
    return _Title(media, tmdb_id, tvdb_id, library_ref, name, engine, tracked)


#: The `now` of a title nobody can ask about: a pick saved with no TMDB id.
NOTHING: dict[str, Any] = {
    "ok": True, "library_ref": None, "tracked": False, "follows": False, "setup": "",
    "outage": None, "mail": None, "mailed": False, "item": None, "copy": None, "evicted": None,
    "airs": None, "comes": None, "comes_short": None, "at_home": False, "out_since": None, "seasons": [], "plex": None,
}  # fmt: skip


def build(
    conn: sqlite3.Connection, secret_key: str, username: str, ref: str
) -> dict[str, Any] | None:
    """The `now` of the title *ref* as *username* is told it; only ``library_ref``, the ref to
    follow, of an evicted film's library ref; None for a ref that is not found."""
    title = _title(conn, username, ref)
    if title is None:
        return None
    if isinstance(title, str):
        return {"library_ref": title}
    admin = get_user_role(conn, username) == "admin"
    found = titles.built(conn, secret_key)
    view = catalog.download_view()
    held: Mapping[str, Any] = {}
    if title.tmdb_id and (title.kind == "tv" or title.library_ref is None):
        held = catalog.held_details(title.kind, title.tmdb_id) or {}
    tvdb_id = title.tvdb_id or held.get("tvdb_id")
    # A library title is known by Plex's name, which its rows with no id go by.
    name = title.name if title.library_ref else str(held.get("title") or title.name)
    library_ref = title.library_ref
    if library_ref is None and title.tmdb_id:
        year = held.get("year") or (title.tracked.year if title.tracked else None)
        library_ref = library_of(conn, secret_key).library_ref(
            title.kind, title.tmdb_id, name, view, year=year, tvdb_id=tvdb_id
        )
    item, copy = _rows(conn, found, title.key, username, library_ref is not None, admin=admin)
    away = lost.away(conn, title.tracked.key) if title.engine and title.tracked else frozenset()
    seasons: list[dict[str, Any]] = []
    if title.kind == "tv":
        seasons = _seasons(
            conn, view, found, username, title, tvdb_id=tvdb_id, name=name, held=held, admin=admin
        )
        _mark_away(conn, seasons, title, away, username)
    email = get_user_email(conn, username)
    # A season asked for by itself has a notice of its own.
    asked_seasons = {s["number"] for s in seasons if s["part"]}
    if item is not None and item.get("arriving"):
        # In place, a season waits only for Plex: its mail is still to come.
        asked_seasons |= {
            e.season for row in found.rows if row.item["key"] == title.key for e in row.arrived
        }
    if item is not None and item.get("told") == titles.MISFILED:
        item = None  # ``plex`` says it
    outage = titles.told_outage(found.outage, admin=admin)
    evicted = airs = None
    at_home, out_since = False, None
    if title.kind == "movie" and library_ref is None:
        evicted = _evicted_film(conn, username, title.tmdb_id, admin=admin)
        airs, at_home, out_since = _airs(conn, title.tracked, held)
    # A download that waits for the missing disk is no answer: the press stands in its place.
    if title.kind == "movie" and title.tracked and away:
        item = None if lost.waits_for_away(conn, title.tracked.key) else item
        # What Plex still lists cannot be played: a play link would stand in for the new copy.
        item = item and {**item, "play": None}
    plex = _plex(conn, title, library_ref, away=bool(away), arriving=item is not None, admin=admin)
    if (
        plex
        and plex["note"] == _LOST
        and copy is None
        and (again := _film_again(conn, title, admin))
    ):
        plex["request"] = again
    elif plex and title.kind == "movie" and away and item is None:
        assert title.tracked is not None
        if lost.may_get_away(conn, title.tracked, title.name, None, (), user=username):
            plex |= {"note": _AWAY_AGAIN, "request": _again_request(title.tracked.key)}
    elif plex and plex["note"] == _AWAY and any("again" in s for s in seasons):
        plex["note"] = _AWAY_AGAIN
    return {
        "ok": True,
        "library_ref": library_ref,
        "tracked": title.tracked is not None,
        "follows": _follows(conn, title),
        "setup": setup_note(conn, "admin" if admin else "viewer") or "",
        "outage": outage or None,
        "mail": mail_of(conn, secret_key, username, email),
        "mailed": bool(title.tmdb_id)
        and has_notice(
            conn,
            username,
            email,
            title.kind,
            title.tmdb_id or 0,
            tvdb_id,
            seasons=(None, *asked_seasons),
        ),
        "item": item,
        "copy": copy,
        "evicted": evicted,
        "airs": airs,
        "comes": date_words("movie", airs, at_home=at_home) if airs else None,
        "comes_short": date_words("movie", airs, at_home=at_home, short=True) if airs else None,
        "at_home": at_home,
        "out_since": out_since,
        "seasons": seasons,
        "plex": plex,
    }


def _plex(
    conn: sqlite3.Connection,
    title: _Title,
    library_ref: str | None,
    *,
    away: bool,
    arriving: bool,
    admin: bool,
) -> dict[str, Any] | None:
    """Why a file the engine holds does not play as this title, and what its cards say then;
    for an admin also that a film's page plays a file of another. None where neither is so.
    *arriving*: something of it is on its way, or has only just landed. *away*: it is a film
    that cannot be played while its disk is away, which is said also as it is fetched anew."""
    if away and title.kind == "movie":
        return {"note": _AWAY, "badge": unplayed_words("away", "movie")}
    # A show that plays says nothing of one wrong episode among its right ones.
    if title.engine is None or (library_ref is not None and not (admin and title.kind == "movie")):
        return None
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import plex_match

    if library_ref is not None:
        key = library_ref.partition("-")[2]
        wrong = next((m for m in plex_match.mismatches(conn) if m.media_id == key), None)
        if wrong is None:
            return None
        # It plays, so it has no badge: nothing of it is held up.
        return {"note": f"Plex plays the file of {wrong.ours} here."}
    else:
        if title.tracked is None:
            return None
        ours = (title.kind, title.tracked.key.tmdb_id)
        try:
            files = [f.path for f in title.engine.files_of(title.tracked.key)]
        except (EngineError, sqlite3.Error):
            return None
        if not files:
            return None
        wrong = next((m for m in plex_match.mismatches(conn) if (m.kind, m.tmdb_id) == ours), None)
    if wrong is not None and admin:
        theirs = "another title of that name" if wrong.theirs == wrong.ours else wrong.theirs
        note = f"It’s here, but Plex has it filed as {theirs}, so it can’t be played."
        return {"note": note, "badge": _said_of("misfiled", title.kind)}
    if wrong is None and arriving:
        return None
    why, note = _why_unplayable(conn, *ours, files)
    if not note and admin:
        note = "It’s in place, and waits for Plex to list it."
    elif not note:
        note = "It’s here, and can be played as soon as the library has listed it."
    return {"note": note, "badge": _said_of(why, title.kind)}


def _said_of(why: str, kind: str) -> str:
    """Why a title does not play, in few words. That Plex files it under another is nothing a card
    can do about."""
    return unplayed_words("unknown" if why == "misfiled" else why, kind)


def held_back(
    conn: sqlite3.Connection, engine: Engine, key: TitleKey, season: int | None = None
) -> dict[str, str] | None:
    """What a page outside Watch says of a title, or one season, whose files the engine holds and
    nobody can play: the ``note`` and ``badge`` the title's own page gives anyone. None where
    nothing is held, or only Plex's listing is waited for."""
    try:
        files = [f.path for f in engine.files_of(key, season)]
    except (EngineError, ValueError, sqlite3.Error):
        return None
    if not files:
        return None
    why, note = _why_unplayable(conn, key.kind, key.tmdb_id, files)
    return {"note": note, "badge": _said_of(why, key.kind)} if note else None


def _why_unplayable(
    conn: sqlite3.Connection, kind: Literal["movie", "tv"], tmdb_id: int, files: list[str]
) -> tuple[str, str]:
    """Why nobody can play *files*, those the engine holds of a title: ``misfiled``, else as
    ``catalog.why_unplayed`` says; and that in words for anyone, "" where they only wait for
    Plex to list them."""
    from mediaman.domain.engine.library import plex_match

    why = "misfiled"
    if not any((m.kind, m.tmdb_id) == (kind, tmdb_id) for m in plex_match.mismatches(conn)):
        why = catalog.why_title_unplayed(conn, kind, tmdb_id, files)
    notes = {
        "misfiled": "It’s here, but it can’t be played just now.",
        "unset": "It’s here, but Plex isn’t set up yet, so it can’t be played.",
        "away": _AWAY,
        "lost": _LOST,
        "unknown": "It’s here, but it can’t be played right now. Try again in a moment.",
    }
    return why, notes.get(why, "")


def _film_again(conn: sqlite3.Connection, title: _Title, admin: bool) -> dict[str, Any] | None:
    """The request that gets the lost film again; None where this person's would be refused."""
    if title.kind != "movie" or title.tracked is None:
        return None
    if not lost.is_offered(conn, title.tracked, title.name, admin=admin):
        return None
    return _again_request(title.tracked.key)


def _again_request(key: TitleKey, **body: Any) -> dict[str, Any]:
    return {"url": f"/api/watch/title/tmdb-{key.kind}-{key.tmdb_id}/again", "body": body}


def _mark_away(
    conn: sqlite3.Connection,
    seasons: list[dict[str, Any]],
    title: _Title,
    away: Collection[EpisodeRef | None],
    username: str,
) -> None:
    """Say of each season which of its episodes cannot be played while their disk is away, and
    what gets them again where this person may."""
    for season in seasons:
        number = season["number"]
        episodes = sorted(e.number for e in away if e is not None and e.season == number)
        if not episodes:
            continue
        season["away"] = episodes
        assert title.tracked is not None
        if lost.waits_for_away(conn, title.tracked.key, number):
            season["part"] = None
        if lost.may_get_away(conn, title.tracked, title.name, number, episodes, user=username):
            again = _again_request(title.tracked.key, season=number, episodes=episodes)
            season["again"] = again


def _unplayed(
    conn: sqlite3.Connection, title: _Title, number: int, numbers: Collection[int]
) -> dict[int, str]:
    """Why Plex does not play each of *numbers*, episodes of season *number* that the engine
    holds: ``misfiled`` (under another show), else as ``catalog.why_unplayed`` says."""
    if not numbers or title.engine is None or title.tracked is None:
        return {}
    from mediaman.domain.engine.library import plex_match

    key = title.tracked.key
    try:
        files = title.engine.files_of(key, number)
    except (EngineError, ValueError, sqlite3.Error):
        return {}
    paths = {
        e.number: f.path
        for f in files
        for e in f.episodes
        if e.season == number and e.number in numbers
    }
    if not paths:
        return {}
    wrong = {
        path
        for m in plex_match.mismatches(conn)
        if (m.kind, m.tmdb_id) == (title.kind, key.tmdb_id)
        for path in m.files
    }
    found = catalog.why_unplayed(conn, title.kind, key.tmdb_id, list(paths.values()))
    return {n: "misfiled" if path in wrong else found[path] for n, path in paths.items()}


def _rows(
    conn: sqlite3.Connection,
    found: titles.Built,
    key: str,
    username: str,
    there: bool,
    *,
    admin: bool,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The title's row of the list while something of it is on its way, whoever asked for it,
    and the row of a copy to take the place of what is there, for whoever Downloads shows it."""
    rows = {row.item["key"]: row for row in found.rows}
    item = titles.one(conn, found, key, username, admin=admin)
    # What arrived lately is not on its way.
    if item is not None and item["state"] == "ready":
        item = None
    copy = None
    parts = rows[key].parts if item is not None else ()
    # What is to replace a film's file that a person marked is looked for as if none were there.
    if (
        item is not None
        and there
        and parts
        and all(
            p.another or ((p.replaces or p.costs_none) and item["kind"] == "film") for p in parts
        )
    ):
        if admin or item["mine"]:
            copy = item
        item = None
    else:
        better = titles.one(conn, found, f"{key}:better", username, admin=admin)
        if better is not None and (
            admin or (better["mine"] and rows[f"{key}:better"].item["group"] != "back")
        ):
            copy = better
    return (
        None if item is None else {"looking": False, "told": None, **item},
        None if copy is None else {"looking": False, "told": None, **copy},
    )


def _evicted_film(
    conn: sqlite3.Connection, username: str, tmdb_id: int | None, *, admin: bool
) -> dict[str, Any] | None:
    if not tmdb_id:
        return None
    gone = next(
        (
            e
            for e in lib.evicted_titles(conn, lib.scanned_library_ids(conn), tmdb_ids=[tmdb_id])
            if e.kind == "movie" and e.tmdb_id == tmdb_id
        ),
        None,
    )
    if gone is None:
        return None
    place = kept_place(conn, username, gone.media_key)
    return {
        "said": _sayer(conn, admin=admin)(gone),
        "kept_place": None if place is None else int(place),
        "request": all_titles.again_request(gone.title, gone.tmdb_id),
    }


def _sayer(conn: sqlite3.Connection, *, admin: bool) -> Callable[[lib.Evicted], str]:
    """Says when a film or season was evicted, and what for, as this person is told it."""
    keep_free = read_eviction_config(conn).keep_free_gb
    zone = scan_zone(conn)
    return lambda gone: all_titles.evicted_said(
        gone, keep_free, admin=admin, now=now_utc(), zone=zone
    )


def _airs(
    conn: sqlite3.Connection, tracked: Title | None, held: Mapping[str, Any]
) -> tuple[str | None, bool, str | None]:
    """The day a film that is not out yet comes out, whether that is the day it can be had at
    home rather than its cinema date, and the day of one that came out lately."""
    if tracked and tracked.release_date:
        from mediaman.domain.engine.metadata.refresh import home_dated_films

        said: str | None = tracked.release_date.isoformat()
        at_home = tracked.key.tmdb_id in home_dated_films(conn)
    else:
        said = held.get("home_date") or held.get("release_date")
        at_home = bool(held.get("home_date"))
    if is_still_to_air(said):
        return said, at_home, None
    lately = said and said >= (now_utc().date() - _LATELY).isoformat()
    return None, False, said if lately else None


def _seasons(
    conn: sqlite3.Connection,
    view: catalog.DownloadView,
    found: titles.Built,
    username: str,
    title: _Title,
    *,
    tvdb_id: int | None,
    name: str,
    held: Mapping[str, Any],
    admin: bool,
) -> list[dict[str, Any]]:
    """Every season the engine, TMDB as last heard or the library knows of the show."""
    state = None
    if title.engine is not None and title.tracked is not None:
        key = title.tracked.key
        try:
            state = title.engine.states([key]).get(key)
        except (EngineError, sqlite3.Error):
            state = None
    engine = {s.number: s for s in state.seasons} if state else {}
    out = {n: s.aired for n, s in engine.items()}
    parts = titles.parts(found, title.key, out)
    libraries = lib.scanned_library_ids(conn)
    evicted: dict[int, lib.Evicted] = {}
    if title.tmdb_id or tvdb_id:
        for e in lib.evicted_titles(
            conn,
            libraries,
            tmdb_ids=[title.tmdb_id] if title.tmdb_id else [],
            tvdb_ids=[tvdb_id] if tvdb_id else [],
        ):
            if e.kind != "movie" and e.season_number is not None:
                # Newest first.
                evicted.setdefault(e.season_number, e)
    show = show_ids(conn, title.tmdb_id, tvdb_id, title.tracked, name)
    listed = library_seasons(conn, show)
    tmdb = {s["number"]: s for s in beside({*engine, *listed}, held.get("tmdb_seasons", ()))}
    numbers = {*tmdb, *parts, *evicted, *listed}
    # Specials nobody has or wants are no season of the list.
    numbers |= {n for n, s in engine.items() if n or s.with_file or s.wanted}
    standings = season_standings(
        conn,
        view,
        username,
        tmdb_id=title.tmdb_id,
        tvdb_id=tvdb_id,
        title=name,
        seasons=[
            {"number": n, "episode_count": tmdb.get(n, {}).get("episode_count")} for n in numbers
        ],
        air_dates={n: s.get("air_date") for n, s in tmdb.items()},
    )
    say = _sayer(conn, admin=admin)
    seasons = []
    for number in sorted(numbers):
        standing, of = standings[number], engine.get(number)
        status = standing["status"]
        part = parts.get(number)
        coming = cast("list[dict[str, Any]]", part.pop("coming")) if part else []
        if of is not None and len(coming) > of.episodes - of.with_file:
            # What has landed since the list of downloads was read is here, and comes no more.
            landed = _landed(title, number)
            coming = [e for e in coming if e["n"] not in landed]
        if of is not None and of.with_file:
            status = "held" if status == "held" else "partly_held"
        # Also where Plex lists a season the engine has no file of and is fetching.
        elif part:
            status = _PART_STATUS[str(part["state"])]
        airs = of.next_airing.isoformat() if of and of.next_airing else None
        if airs is None and is_still_to_air(day := tmdb.get(number, {}).get("air_date")):
            airs = day
        gone = evicted.get(number) if part is None and status != "held" else None
        seasons.append(
            {
                "number": number,
                **standing,
                "status": status,
                "have": of.with_file if of else None,
                "out": of.aired if of else None,
                "all": of.episodes if of else None,
                "stopped": of.stopped if of else 0,
                # Beside those counted too: no longer listed by the guide, and looked for or not.
                "unlisted": of.unlisted if of else 0,
                "sought": of.sought if of else 0,
                "airs": airs,
                "evicted": {"said": say(gone)} if gone else None,
                "part": _part(part, admin=admin) if part else None,
                "coming": coming,
            }
        )
    return seasons


def _landed(title: _Title, number: int) -> set[int]:
    if title.engine is None or title.tracked is None:
        return set()
    try:
        listed = title.engine.episodes(title.tracked.key, number)
    except (EngineError, ValueError, sqlite3.Error):
        return set()
    return {e.episode.number for e in listed if e.has_file}


def _part(part: Mapping[str, Any], *, admin: bool) -> dict[str, Any]:
    """*part* as an admin, or a viewer, is told it."""
    said = {k: part[k] for k in _PART}
    said["looking"] = bool(said["looking"])
    said.update({k: part[k] for k in ("sought", "next_look") if k in part})
    if said["stuck"] and not admin:
        said["stuck"] = said["stuck"] if said["stuck"] in ("room", "disk") else "admin"
    if "asks" in part:
        said["asks"] = part["asks"] if admin else {**part["asks"], "page": ""}
    return said


def _engine_row(
    conn: sqlite3.Connection, kind: Literal["movie", "tv"], tmdb_id: int
) -> sqlite3.Row | None:
    """The engine's own row of the title: its id, and for a show whether it takes the seasons
    announced later."""
    sql = (
        "SELECT id, 0 AS follows FROM engine_movies WHERE tmdb_id = ?"
        if kind == "movie"
        else "SELECT id, monitored AND monitor_new != 'none' AS follows, status FROM engine_series"
        " WHERE tmdb_id = ?"
    )
    row: sqlite3.Row | None = conn.execute(sql, (tmdb_id,)).fetchone()
    return row


def _follows(conn: sqlite3.Connection, title: _Title) -> bool:
    if title.kind != "tv" or title.tracked is None:
        return False
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.metadata.schedule import ENDED

    row = _engine_row(conn, title.kind, title.tracked.key.tmdb_id)
    # None is to come of a show that has ended.
    return row is not None and bool(row["follows"]) and (row["status"] or "").lower() not in ENDED


def _guide(
    conn: sqlite3.Connection, secret_key: str, title: _Title, number: int, there: Collection[int]
) -> list[dict[str, Any]]:
    """The episodes TMDB lists of a season nobody has asked for that are not among *there*."""
    client = TmdbClient.from_db(conn, secret_key)
    if client is None or title.tmdb_id is None or there:
        return []
    try:
        found = catalog.season(client, title.tmdb_id, number)
    except (catalog.TmdbUnavailable, disk_cache.Refused):
        return []
    return [
        {
            "number": int(n),
            "title": told["title"],
            "day": told["aired"],
            "state": "stopped" if is_still_to_air(told["aired"]) is False else "later",
        }
        for n, told in sorted((found or {"episodes": {}})["episodes"].items(), key=_by_number)
        if n.isdecimal()
    ]


def _by_number(told: tuple[str, object]) -> int:
    return int(told[0]) if told[0].isdecimal() else 0


def missing(
    conn: sqlite3.Connection,
    secret_key: str,
    username: str,
    ref: str,
    number: int,
    there: Collection[int],
) -> list[dict[str, Any]]:
    """The episodes of season *number* that the engine lists and are not among *there*, by
    number: ``moving`` (a download of it is on its way), ``landed`` (its file is here, for Plex to
    list), ``later`` (not aired),
    ``stopped`` (not wanted), ``looking``,
    or, of one that is here and did not just come, why it does not play (``_unplayed``), with
    ``again`` where its lost file can be got again. An admin is told of each whether it is
    wanted. Of a season the engine does not list, TMDB's episodes, ``stopped`` or ``later``."""
    title = _title(conn, username, ref)
    if not isinstance(title, _Title):
        return []
    listed: tuple[EpisodeState, ...] = ()
    if title.engine is not None and title.tracked is not None:
        with contextlib.suppress(EngineError, ValueError):
            listed = title.engine.episodes(title.tracked.key, number)
    if not listed or title.engine is None or title.tracked is None:
        return _guide(conn, secret_key, title, number, there)
    admin = get_user_role(conn, username) == "admin"
    found = titles.built(conn, secret_key)
    rows = [row for row in found.rows if row.item["key"] == title.key]
    downloads = [p for row in rows for p in row.parts if p.download is not None]
    moving = {e.number for p in downloads for e in p.episodes if e.season == number}
    # One that is replacing a file brings nothing that was not here.
    new = {
        e.number for p in downloads for e in p.episodes if e.season == number and e not in p.here
    }
    new |= {e.number for row in rows for e in row.arrived if e.season == number}
    held = {e.episode.number for e in listed if e.has_file}
    unplayed = _unplayed(conn, title, number, held - new - set(there))
    again = lost.offered(
        conn, title.tracked, title.name, number,
        {n for n, why in unplayed.items() if why == "lost" and n not in moving}, admin=admin,
    )  # fmt: skip
    today = now_utc().date()
    said = []
    for episode in listed:
        n = episode.episode.number
        if n in there:
            continue
        if n in unplayed:
            state = unplayed[n]
        elif episode.has_file:
            state = "landed"
        elif n in moving:
            state = "moving"
        elif episode.air_date is None or episode.air_date > today:
            state = "later"
        else:
            state = "looking" if episode.wanted else "stopped"
        entry = {
            "number": n,
            "title": episode.title,
            "day": episode.air_date.isoformat() if episode.air_date else None,
            "state": state,
        }
        if n in unplayed:
            entry["why"] = _said_of(state, title.kind)
        if n in again:
            entry["again"] = True
        if admin:
            entry["wanted"] = episode.wanted
        said.append(entry)
    return said


@router.get("/api/watch/title/{ref}/now")
def api_watch_title_now(
    ref: str, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    if not REF_RE.fullmatch(ref):
        return not_found()
    if not _NOW_LIMITER.check(username):
        return respond_err("too_many_requests", status=429)
    body = build(get_db(), request.app.state.config.secret_key, username, ref)
    return not_found() if body is None else respond_ok(body)


class _Again(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Of a show, the season and its episodes; neither of a film.
    season: int | None = Field(default=None, ge=0, le=9999)
    episodes: list[int] = Field(default_factory=list, max_length=1000)


@router.post("/api/watch/title/{ref}/again")
def api_watch_title_again(
    ref: str, body: _Again, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """Get again what the title holds whose file is gone from its disk, which is looked at anew,
    or is on a disk that is away."""
    conn = get_db()
    title = _title(conn, username, ref)
    if not isinstance(title, _Title) or (title.kind == "tv") != (body.season is not None):
        return not_found()
    if title.engine is None:
        return respond_err(
            "unavailable", status=503, message="Downloads aren’t answering right now."
        )
    if title.tracked is None:
        return not_found()
    secret_key = request.app.state.config.secret_key
    # Plex may have listed it since the page was read, under another name.
    library_ref = (build(conn, secret_key, username, ref) or {}).get("library_ref")
    # Plex lists a film on a disk that is away all the same.
    if title.kind == "movie" and library_ref and not lost.away(conn, title.tracked.key):
        return respond_ok({"back": True, "message": lost.PLAYS})

    def played() -> set[int]:
        # As the page has it: of a show Plex does not list, the disk alone tells.
        if not library_ref or body.season is None:
            return set()
        key = library_ref.partition("-")[2]
        try:
            _season, listed = season_in_plex(
                open_plex(request, conn), lib.scanned_library_ids(conn), key, body.season
            )
        except PlexItemNotFound as exc:
            raise lost.Unsure(lost.DROPPED) from exc
        except PlexError as exc:
            raise lost.Unsure(lost.NO_ANSWER) from exc
        return {e.index for e in listed}

    return respond(
        lost.get_again(
            conn, title.engine, title.tracked, name=title.name, season=body.season,
            episodes=body.episodes, played=played, user=username,
            secret_key=secret_key, client_ip=get_client_ip(request),
        )
    )  # fmt: skip


@router.get("/api/watch/title/{ref}/find")
def api_watch_title_find(
    ref: str,
    q: str = Query("", max_length=100),
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """The episodes of a show whose name holds *q*, of three letters or more, at most seven."""
    if not REF_RE.fullmatch(ref):
        return not_found()
    if not _FIND_LIMITER.check(username):
        return respond_err("too_many_requests", status=429)
    title = _title(get_db(), username, ref)
    if title is None:
        return not_found()
    typed = q.strip().casefold()
    items: list[dict[str, Any]] = []
    if (
        len(typed) >= 3
        and isinstance(title, _Title)
        and title.kind == "tv"
        and title.engine is not None
        and title.tracked is not None
    ):
        try:
            listed = title.engine.episodes(title.tracked.key)
        except (EngineError, ValueError):
            listed = ()
        for e in listed:
            if typed in e.title.casefold():
                items.append(
                    {"season": e.episode.season, "episode": e.episode.number, "title": e.title}
                )
                if len(items) == _MOST_FOUND:
                    break
    return respond_ok({"items": items})


__all__ = ["NOTHING", "build", "missing", "router"]
