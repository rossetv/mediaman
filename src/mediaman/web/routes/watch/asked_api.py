"""The Watch page's row of what the person asked for and has not watched, as JSON: what is
there, then what is on its way, then what is not out yet.

Only the person's own requests, an admin's too. It never waits for TMDB.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, cast, get_args

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.acquisition import answer_within
from mediaman.domain.acquisition._types import RadarrMovie, SonarrSeries
from mediaman.domain.acquisition.state import (
    season_on_disk,
    series_still_to_air,
    waits_its_turn,
)
from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.downloads.format import extract_poster_url, next_movie_release
from mediaman.domain.engine import api as engine_api
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc, parse_iso_strict_utc, parse_iso_utc
from mediaman.shared.title_states import (
    ACTION_DOWNLOADING,
    ACTION_IN_LIBRARY,
    ACTION_NEEDS_ATTENTION,
    ACTION_PARTIAL,
    ACTION_QUEUED,
)
from mediaman.web.repository import asked
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.seen_titles import TitleKey, person_marks
from mediaman.web.repository.watch_progress import get_progress
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.watch.card_marks import card_marks, scored, title_key
from mediaman.web.routes.watch.catalog_api import held_fields
from mediaman.web.routes.watch.pages import movie_subtitle, poster_url, resumable, show_subtitle

router = APIRouter()

# The page asks again when it is come back to and, while something downloads, once a minute.
_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

_LIMIT = 200

# A card poster at twice its widest drawing, 170 CSS px in a touch screen's row, snapped up
# to a poster width.
_CARD_WIDTH = 360
# A file Plex does not list by then is not one the library will hold.
_LISTED_WITHIN = timedelta(days=2)
# Where nothing says when its file came.
_READY_WITHIN = timedelta(days=14)
# How far ahead the engine's calendar is read for when a film asked for comes out.
_RELEASES_AHEAD = timedelta(days=400)

State = Literal["ready", "arriving", "downloading", "queued", "coming"]
# Where each state comes in the row.
_ORDER = get_args(State)


@router.get("/api/watch/asked")
@answer_within()
def api_watch_asked(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """``items`` are cards as of a discover row, each with its ``state`` (ready, arriving: there
    but not yet in Plex, downloading, queued or coming), ``started`` and ``arrived_at`` of a
    ready one and ``release_date`` of one that is coming, None when unknown. ``held_ref`` is the
    library's own title of it, for a season on its way too, or None. ``complete`` is False when
    Radarr or Sonarr is not set up or did not answer, so that some on their way may be missing."""
    if not _LIMITER.check(username):
        return respond_err("too_many_requests", status=429)
    conn = get_db()
    requests = asked.requests_of(conn, username)
    if not requests:
        asked.remember_shown(conn, username, requests, {})
        return respond_ok({"items": [], "complete": True})
    secret_key = request.app.state.config.secret_key
    libraries = lib.scanned_library_ids(conn)
    client = TmdbClient.from_db(conn, secret_key)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    row = _Row(
        conn,
        username,
        asked.held_library(conn, username, libraries, index),
        catalog.arr_view(conn, secret_key),
        held_fields(conn, username, libraries),
    )
    marks = card_marks(person_marks(conn, username), client)
    items = [
        {**item, **marks(_title_of(item), item["library_ref"], bool(item["watched"]))}
        for item in row.items(requests)
    ]
    scored(conn, items)
    asked.remember_shown(conn, username, requests, row.shown)
    complete = all(row.arr.answers_for(kind) for kind in row.asked_of)
    return respond_ok({"items": items[:_LIMIT], "complete": complete})


@dataclass(slots=True)
class _Row:
    conn: sqlite3.Connection
    username: str
    held: asked.Held
    arr: catalog.ArrView
    fields: Callable[[str | None], dict[str, object]]
    now: datetime = field(default_factory=now_utc)
    #: The kinds of title Radarr or Sonarr was asked about.
    asked_of: set[str] = field(default_factory=set)
    #: The state of the card each request gave, None where it gave none.
    shown: dict[asked.Request, str | None] = field(default_factory=dict)
    _named: dict[str, list[tuple[asked.Kind, int]]] = field(default_factory=dict)
    _by_tvdb: dict[object, int] = field(default_factory=dict)
    # Of the engine: each title's name and year, and when each film it fetches comes out.
    _titles: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    _releases: dict[engine_api.TitleKey, datetime] | None = None

    def __post_init__(self) -> None:
        # The engine lists no titles but those asked about, so none is found by name alone.
        if isinstance(self.arr, catalog.EngineView):
            return
        movies, series = self.arr.caches["radarr_movies"], self.arr.caches["sonarr_series"]
        for tmdb_id, movie in movies.items():
            self._name("movie", tmdb_id, movie)
        for tmdb_id, show in series.items():
            self._name("tv", tmdb_id, show)
            self._by_tvdb.setdefault(show.get("tvdbId"), tmdb_id)

    def _name(self, kind: asked.Kind, tmdb_id: int, entry: Mapping[str, Any]) -> None:
        name = catalog.normalise_title(str(entry.get("title") or ""))
        if name:
            self._named.setdefault(name, []).append((kind, tmdb_id))

    def items(self, requests: Sequence[asked.Request]) -> list[dict[str, Any]]:
        """A card per title, in the best state of any of its requests."""
        known = [self._with_ids(r) for r in requests]
        self.arr.prime((r.kind, r.tmdb_id) for r in known if r.kind and r.tmdb_id)
        titles = [self._title_of(r) for r in known]
        refs = [
            title if title and self.held.is_there(title, request.season) else None
            for request, title in zip(known, titles, strict=True)
        ]
        # By its name alone, what the library holds may be another title than the one deleted.
        unsure = [
            request
            for request, ref in zip(known, refs, strict=True)
            if ref is None or not request.has_id
        ]
        over = asked.is_over(self.conn, self.username, unsure)
        items = []
        self.shown.clear()
        for asked_for, request, title, ref in zip(requests, known, titles, refs, strict=True):
            item = self._item(request, title, ref, request in over)
            if item is not None:
                items.append(item)
            # Missing while its service does not answer, it may still be on its way.
            if item or ref or (request.kind and self.arr.answers_for(request.kind)):
                self.shown[asked_for] = item["state"] if item else self.shown.get(asked_for)
        # A title may be known by its own ref in one request and by TMDB's in another.
        shown: set[str] = set()
        unique = []
        for item in sorted(items, key=_place):
            if not {item["key"], item["ref"]} & shown:
                unique.append(item)
            shown |= {item["key"], item["ref"]}
        return unique

    def _with_ids(self, request: asked.Request) -> asked.Request:
        """*request* with the ids Radarr and Sonarr have for it. By its name only where one of
        all their titles has it."""
        if request.tmdb_id:
            return request
        if request.tvdb_id and isinstance(self.arr, catalog.EngineView):
            return replace(request, tmdb_id=self.arr.tmdb_id_for_tvdb(request.tvdb_id))
        if request.tvdb_id:
            return replace(request, tmdb_id=self._by_tvdb.get(request.tvdb_id))
        name = catalog.normalise_title(request.title)
        found = [f for f in self._named.get(name, []) if request.kind in (None, f[0])]
        if len(found) != 1:
            return request
        kind, tmdb_id = found[0]
        tvdb_id = self.arr.tvdb_id(tmdb_id) if kind == "tv" else None
        return replace(request, kind=kind, tmdb_id=tmdb_id, tvdb_id=tvdb_id)

    def _title_of(self, request: asked.Request) -> str | None:
        """The library title of what was asked for, with its season or without, or None."""
        ref = self.held.ref_of(request)
        if ref is None and request.kind and request.tmdb_id:
            found = self._entry(request.kind, request.tmdb_id)
            year = found.get("year")
            ref = self.held.index.library_ref(
                request.kind,
                request.tmdb_id,
                request.title or str(found.get("title") or ""),
                self.arr,
                year=year if isinstance(year, int) else None,
                tvdb_id=request.tvdb_id,
            )
        return ref if ref and self.held.is_there(ref, None) else None

    def _item(
        self, request: asked.Request, title: str | None, ref: str | None, over: bool
    ) -> dict[str, Any] | None:
        if ref is not None:
            watched = self.held.is_watched(ref, request.season)
            return None if over or watched else self._ready(ref, request)
        if request.kind and not request.tmdb_id and isinstance(self.arr, catalog.EngineView):
            if over:
                return None
            return {**self._requested_card(request, request.kind), "held_ref": title}
        if request.kind is None or not request.tmdb_id:
            return None
        self.asked_of.add(request.kind)
        state, release_date = self._on_its_way(request, request.tmdb_id)
        # Of a show, what is not out yet is none of what was deleted or played.
        if state is None or (over and (request.kind == "movie" or state != "coming")):
            return None
        item = self._on_its_way_card(request, request.kind, request.tmdb_id, state, release_date)
        return {**item, "held_ref": title}

    def _entry(self, kind: str, tmdb_id: int) -> Mapping[str, Any]:
        if isinstance(self.arr, catalog.EngineView):
            return self._engine_entry(self.arr, kind, tmdb_id)
        caches = self.arr.caches
        if kind == "movie":
            return caches["radarr_movies"].get(tmdb_id, RadarrMovie())
        return caches["sonarr_series"].get(tmdb_id, SonarrSeries())

    def _on_its_way(
        self, request: asked.Request, tmdb_id: int
    ) -> tuple[State | None, datetime | None]:
        """The state of a title the library lacks, and when one that is not out is. None when
        nothing fetches it: cancelled, given up on or deleted."""
        kind = "movie" if request.kind == "movie" else "tv"
        entry = self._entry(kind, tmdb_id)
        state, _pct = self.arr.state(kind, tmdb_id)
        # One waiting its turn is on its way: its card says Queued, but it is no longer to come.
        if isinstance(self.arr, catalog.EngineView):
            if state == ACTION_QUEUED and self.arr.waits_its_turn(kind, tmdb_id):
                state = ACTION_DOWNLOADING
            return self._engine_on_its_way(self.arr, request, kind, tmdb_id, state)
        if state == ACTION_QUEUED and waits_its_turn(kind, tmdb_id, self.arr.caches):
            state = ACTION_DOWNLOADING
        if kind == "tv" and request.season is not None:
            state = self._season_state(entry, request.season, state)
        if state in (ACTION_IN_LIBRARY, ACTION_PARTIAL):
            return ("arriving" if self._just_came(request, entry) else None), None
        if state in (ACTION_DOWNLOADING, ACTION_NEEDS_ATTENTION):
            return "downloading", None
        if state != ACTION_QUEUED:
            return None, None
        if kind == "movie":
            if entry.get("isAvailable"):
                return "queued", None
            return "coming", next_movie_release(entry)
        coming, airs = series_still_to_air(cast("SonarrSeries", entry), request.season)
        return ("coming", parse_iso_utc(airs)) if coming else ("queued", None)

    def _engine_entry(self, arr: catalog.EngineView, kind: str, tmdb_id: int) -> Mapping[str, Any]:
        """The engine's name and year of the title, in the shape of an arr entry."""
        if (kind, tmdb_id) not in self._titles:
            try:
                title = arr.engine.title_for("movie" if kind == "movie" else "tv", tmdb_id=tmdb_id)
            except engine_api.EngineError:
                title = None
            found = {"title": title.name, "year": title.year} if title is not None else {}
            self._titles[kind, tmdb_id] = found
        return self._titles[kind, tmdb_id]

    def _engine_on_its_way(
        self,
        arr: catalog.EngineView,
        request: asked.Request,
        kind: str,
        tmdb_id: int,
        state: str | None,
    ) -> tuple[State | None, datetime | None]:
        """``_on_its_way`` of a title the engine fetches."""
        found = arr.title_state(kind, tmdb_id)
        if kind == "tv" and request.season is not None:
            state = _engine_season_state(found, request.season, state)
        if state in (ACTION_IN_LIBRARY, ACTION_PARTIAL):
            return (
                "arriving" if self._engine_just_came(arr, request, kind, tmdb_id) else None
            ), None
        if state in (ACTION_DOWNLOADING, ACTION_NEEDS_ATTENTION):
            return "downloading", None
        if state != ACTION_QUEUED:
            return None, None
        if kind == "movie":
            out = self._release_of(arr, engine_api.TitleKey("movie", tmdb_id))
            return ("coming", out) if out is not None else ("queued", None)
        coming, airs = catalog.still_to_air(found.seasons if found else (), request.season)
        if not coming:
            return "queued", None
        return "coming", datetime.combine(airs, time(), UTC) if airs else None

    def _release_of(self, arr: catalog.EngineView, key: engine_api.TitleKey) -> datetime | None:
        """When the film comes out, if that is still to come."""
        if self._releases is None:
            today = self.now.date()
            try:
                entries = arr.engine.calendar(today, (self.now + _RELEASES_AHEAD).date())
            except engine_api.EngineError:
                entries = ()
            self._releases = {
                e.key: datetime.combine(e.date, time(), UTC)
                for e in entries
                if e.episode is None and e.date > today
            }
        return self._releases.get(key)

    def _engine_just_came(
        self, arr: catalog.EngineView, request: asked.Request, kind: str, tmdb_id: int
    ) -> bool:
        """``_just_came`` by when the engine imported the files."""
        key = engine_api.TitleKey("movie" if kind == "movie" else "tv", tmdb_id)
        try:
            files = arr.engine.files_of(key, request.season if kind == "tv" else None)
        except (engine_api.EngineError, ValueError):
            files = ()
        if files:
            return self.now - max(f.imported_at for f in files) <= _LISTED_WITHIN
        return request.waiting and self.now - request.asked_at <= _READY_WITHIN

    def _requested_card(self, request: asked.Request, kind: asked.Kind) -> dict[str, Any]:
        """The card of a title asked for by its name alone, which the engine cannot look up:
        shown as asked for."""
        ref = f"asked-{kind}-{catalog.normalise_title(request.title)}"
        return {
            **catalog.discover_card(
                ref=ref,
                kind="movie" if kind == "movie" else "show",
                title=request.title,
                year=None,
                poster_url=None,
                rating=None,
                library_ref=None,
                download_state=None,
                download_pct=None,
            ),
            **self.fields(None),
            "tmdb_id": None,
            "key": ref,
            "subtitle": None,
            "state": "queued",
            "started": False,
            "arrived_at": None,
            "release_date": None,
        }

    def _just_came(self, request: asked.Request, entry: Mapping[str, Any]) -> bool:
        """Whether Plex may still be about to list what Radarr or Sonarr has."""
        added = parse_iso_utc((entry.get("movieFile") or {}).get("dateAdded"))
        if added is not None:
            return self.now - added <= _LISTED_WITHIN
        # Of a show, its files came after the last of it had aired.
        airings = [
            parse_iso_utc((season.get("statistics") or {}).get("previousAiring"))
            for season in entry.get("seasons") or []
            if request.season in (None, season.get("seasonNumber"))
        ]
        since = max([request.asked_at, *(at for at in airings if at and at <= self.now)])
        return request.waiting and self.now - since <= _READY_WITHIN

    @staticmethod
    def _season_state(entry: Mapping[str, Any], number: int, state: str | None) -> str | None:
        season = next(
            (s for s in entry.get("seasons") or [] if s.get("seasonNumber") == number), None
        )
        if season is None:
            return None
        if season_on_disk(season):
            return ACTION_IN_LIBRARY
        if state in (ACTION_DOWNLOADING, ACTION_NEEDS_ATTENTION):
            return state
        return ACTION_QUEUED if season.get("monitored") and entry.get("monitored", True) else None

    def _ready(self, ref: str, request: asked.Request) -> dict[str, Any]:
        kind, _, key = ref.partition("-")
        title: lib.LibraryMovie | lib.LibraryShow
        if kind == "movie":
            title = self.held.movies[key]
            subtitle = movie_subtitle(title)
            started = resumable(get_progress(self.conn, self.username, [key]).get(key))
            tmdb_id = title.tmdb_id or request.tmdb_id
        else:
            title = self.held.shows[key]
            seen = self.held.seen_shows.get(key, lib.ShowSeen())
            subtitle = show_subtitle(title, seen)
            # Not by a season seen to its end, nor by one not asked for: the next one is new.
            started = any(
                s.seen and not s.watched
                for number, s in seen.seasons.items()
                if request.season in (None, number)
            )
            tmdb_id = request.tmdb_id
        added_at = parse_iso_strict_utc(title.added_at)
        return {
            **catalog.discover_card(
                ref=ref,
                kind="movie" if kind == "movie" else "show",
                title=title.title,
                year=title.year,
                poster_url=f"{poster_url(key)}?w={_CARD_WIDTH}",
                rating=None,
                library_ref=ref,
                download_state=None,
                download_pct=None,
            ),
            **self.fields(ref),
            "tmdb_id": tmdb_id,
            "key": _key(kind, tmdb_id, ref),
            "held_ref": ref,
            "subtitle": subtitle,
            "state": "ready",
            "started": started,
            "arrived_at": added_at.isoformat() if added_at else None,
            "release_date": None,
        }

    def _on_its_way_card(
        self,
        request: asked.Request,
        kind: asked.Kind,
        tmdb_id: int,
        state: State,
        release_date: datetime | None,
    ) -> dict[str, Any]:
        entry = self._entry(kind, tmdb_id)
        details = catalog.held_details(kind, tmdb_id) or {}
        poster = catalog.tmdb_image_url(extract_poster_url(entry.get("images")), "w342")
        year = entry.get("year") or details.get("year")
        download_state, download_pct = self.arr.state(kind, tmdb_id)
        ref = f"tmdb-{kind}-{tmdb_id}"
        return {
            **catalog.discover_card(
                ref=ref,
                kind="movie" if kind == "movie" else "show",
                title=str(entry.get("title") or request.title),
                year=year if isinstance(year, int) else None,
                poster_url=poster or details.get("poster_url"),
                rating=None,
                library_ref=None,
                download_state=download_state if state == "downloading" else None,
                download_pct=download_pct,
            ),
            **self.fields(None),
            "tmdb_id": tmdb_id,
            "key": _key(kind, tmdb_id, ref),
            "subtitle": None,
            "state": state,
            "started": False,
            "arrived_at": None,
            "release_date": release_date.date().isoformat() if release_date else None,
        }


def _engine_season_state(
    found: engine_api.TitleState | None, number: int, state: str | None
) -> str | None:
    """``_Row._season_state`` of a show the engine fetches."""
    season = next((s for s in found.seasons if s.number == number), None) if found else None
    if season is None:
        return None
    if catalog.season_held(season):
        return ACTION_IN_LIBRARY
    if state in (ACTION_DOWNLOADING, ACTION_NEEDS_ATTENTION):
        return state
    return ACTION_QUEUED if season.wanted else None


def _key(kind: str, tmdb_id: int | None, ref: str) -> str:
    """What a card stays under when its title comes into the library."""
    return f"{'movie' if kind == 'movie' else 'tv'}-{tmdb_id}" if tmdb_id else ref


def _title_of(item: Mapping[str, Any]) -> TitleKey | None:
    return title_key("movie" if item["kind"] == "movie" else "tv", item["tmdb_id"])


def _place(item: dict[str, Any]) -> tuple[int, bool, float, str]:
    """Where a card stands: ready ones by when they came, the newest first and those begun last,
    coming ones by when they do, those with no date last."""
    when = 0.0
    if item["state"] == "ready":
        arrived = parse_iso_utc(item["arrived_at"])
        when = -arrived.timestamp() if arrived else 0.0
    elif item["state"] == "coming":
        out = parse_iso_utc(item["release_date"])
        when = out.timestamp() if out else float("inf")
    return _ORDER.index(item["state"]), item["started"], when, item["title"].casefold()


__all__ = ["router"]
