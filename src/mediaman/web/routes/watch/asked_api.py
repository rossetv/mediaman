"""The Watch page's row of what the person asked for and has not watched, as JSON: what is
there, then what is on its way, then what is not out yet.

Only the person's own requests, an admin's too. It never waits for TMDB.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, Literal, cast, get_args

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import titles
from mediaman.domain.downloads.card_words import date_words
from mediaman.domain.downloads.queue.from_engine import film_out
from mediaman.domain.engine import api as engine_api
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexItemNotFound,
    PlexSeason,
    PlexShow,
    PlexWatch,
)
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.library.seasons import is_still_to_air
from mediaman.domain.media_actions import lost
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc, parse_iso_strict_utc, parse_iso_utc
from mediaman.shared.title_states import (
    ACTION_DOWNLOADING,
    ACTION_NEEDS_ATTENTION,
    ACTION_QUEUED,
    ACTION_WAITING_FOR_SPACE,
    unplayed_words,
)
from mediaman.web.repository import asked, seen_titles
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.seen_titles import TitleKey, person_marks
from mediaman.web.repository.watch_progress import (
    KeptProgress,
    WatchProgress,
    get_progress,
    kept_places_of,
    progress_of_shows,
)
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.watch.card_marks import card_marks, scored, title_key
from mediaman.web.routes.watch.catalog_api import _with_kept, held_fields
from mediaman.web.routes.watch.pages import (
    _primary_episode,
    held_show_tmdb_ids,
    movie_subtitle,
    play_href,
    poster_url,
    resumable,
    show_subtitle,
)
from mediaman.web.routes.watch.shown import shown_by

router = APIRouter()

# The page asks again when it is come back to and, while something downloads, once a minute.
_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, key="actor")

_LIMIT = 200

# A card poster at twice its widest drawing, 170 CSS px in a touch screen's row, snapped up
# to a poster width.
_CARD_WIDTH = 360
# A file Plex does not list by then is not one the library will hold.
_LISTED_WITHIN = timedelta(days=2)

# How long what is only looked for stands first in the row, with what is coming in.
_JUST_ASKED = timedelta(days=1)
_LONG_AGO = datetime.min.replace(tzinfo=UTC)

State = Literal["ready", "arriving", "downloading", "queued", "coming"]
# The states under which a title has a download; one waiting its turn is on its way too.
_FETCHED = (ACTION_DOWNLOADING, ACTION_NEEDS_ATTENTION, ACTION_WAITING_FOR_SPACE, ACTION_QUEUED)
# Where each state comes in the row.
_ORDER = get_args(State)


@router.get("/api/watch/asked")
def api_watch_asked(request: Request, username: str = Depends(get_current_user)) -> JSONResponse:
    """``items`` are cards as of a discover row, each with its ``state`` (ready, arriving: there
    but not yet in Plex, downloading, queued or coming), ``started`` and ``arrived_at`` of a
    ready one, where its poster's ``play`` goes (None when nothing can be played), its
    ``ready_note`` where only some episodes are coming ("1 of 3 episodes is ready"), and
    ``release_date`` of one that is coming, None when unknown. ``says`` is how one on its way stands,
    in the words of every page, None where nothing tells. ``held_ref`` is the
    library's own title of it, for a season on its way too, or None. ``complete`` is False when
    the download engine is off, starting or did not answer, so that some on their way may be
    missing. ``setup`` says why nothing is searched for while setup is not done, else "".
    Each ``arrived`` in the query is a ref the page shows as just arrived: of such a title, the
    card is of what is still to come. A title whose ref is an ``up_next``, in any of its copies,
    has no card."""
    if not _LIMITER.check(username):
        return respond_err("too_many_requests", status=429)
    shown = shown_by(request.query_params)
    if shown is None:
        return respond_err("invalid_request", status=400)
    conn = get_db()
    setup = setup_note(conn, get_user_role(conn, username)) or ""
    requests = asked.requests_of(conn, username)
    if not requests:
        asked.remember_shown(conn, username, requests, {})
        return respond_ok({"items": [], "complete": True, "setup": setup})
    secret_key = request.app.state.config.secret_key
    libraries = lib.scanned_library_ids(conn)
    client = TmdbClient.from_db(conn, secret_key)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    row = _Row(
        conn,
        username,
        libraries,
        asked.held_library(conn, username, libraries, index),
        catalog.download_view(),
        held_fields(conn, username, libraries),
        lambda: titles.built(conn, secret_key),
    )
    marks = card_marks(person_marks(conn, username), client)
    # Imported where used: home_rows builds on this module.
    from mediaman.web.routes.watch.home_rows import with_copies

    playing = with_copies(shown.up_next, index)
    items = [
        {**item, **marks(_title_of(item), item["library_ref"], bool(item["watched"]))}
        for item in row.items(requests, shown.arrived)
        if item.get("held_ref") not in playing
    ]
    scored(conn, items)
    items = items[:_LIMIT]
    asked.remember_shown(conn, username, requests, row.shown, [i["key"] for i in items])
    complete = all(row.view.answers_for(kind) for kind in row.asked_of)
    return respond_ok({"items": items, "complete": complete, "setup": setup})


def ready_cards(conn: sqlite3.Connection, username: str) -> tuple[list[dict[str, Any]], bool]:
    """(the row's ready cards that *username* has not begun, newest first, whether none was left
    out): theirs until they play it, however long ago it came. From the database and the engine's
    memory alone, so it may be asked often: nothing of Plex or of TMDB. While the engine cannot
    answer, every show is left out: a season only partly there would read as ready.

    A TV says a card is ready once for each of its ``arrivals``, names it notes, each with the
    season to say it of or None. A film has one: the title, and when it was first asked for
    since it was last deleted. A show has one for the title, by the first ask of it whatever
    of it is still there, and one for each season asked for that is here with nothing more of it
    on its way, by when that season was asked for. So watching, a file put in anew, a restart or
    a read that fails adds no name, and a season that goes takes only its own: a name is new when
    a season lands, or is here again after it was deleted and asked for anew.

    ``arrival`` is the name of the season Plex added last of those, all that a TV kept before it
    noted ``arrivals``. ``new_season`` is that season's number where ``arrivals`` says it: one
    not watched that was asked for by itself, or came out only since the whole show was."""
    requests = asked.requests_of(conn, username)
    if not requests:
        return [], True
    row = _quick_row(conn, username)
    # Every state in one read: asked for title by title, it costs more the longer the history.
    row.view.prime((r.kind, r.tmdb_id) for r in requests if r.kind and r.tmdb_id)
    near = [r for r in requests if row.may_be_held(r)]
    there = [r for r in near if row.is_held(r)]
    cards = [i for i in row.items(there) if i["state"] == "ready" and not i["started"]]
    cards = cards[:_LIMIT]
    row.name_arrivals(cards, near)
    # Asked once the cards are made and named, so that a read that failed for them is known.
    if row.view.off or row.view.answers_for("tv"):
        return cards, True
    films = [card for card in cards if card["kind"] != "show"]
    return films, len(films) == len(cards)


def owed_cards(conn: sqlite3.Connection, username: str) -> list[dict[str, Any]]:
    """While downloads are off or starting, when the row cannot say what is on its way: a card
    for each title that *username* is still owed a mail of and the library lacks."""
    if isinstance(catalog.download_view(), catalog.EngineView):
        return []
    requests = [r for r in asked.requests_of(conn, username) if r.waiting and r.tmdb_id and r.kind]
    if not requests:
        return []
    row = _quick_row(conn, username)
    over = asked.is_over(conn, username, requests)
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.metadata.refresh import home_dated_films

    home_dated = home_dated_films(conn)
    cards: dict[str, dict[str, Any]] = {}
    for request in requests:
        ref = row.held.ref_of(request)
        if request in over or (ref and row.held.is_there(ref, request.season)):
            continue
        kind, tmdb_id = cast(asked.Kind, request.kind), cast(int, request.tmdb_id)
        key = f"{kind}-{tmdb_id}"
        details = catalog.held_details(kind, tmdb_id) or {}
        day = asked.day_out(conn, kind, tmdb_id, request.season)
        home = None if day else details.get("home_date")
        released = day or home or details.get("release_date")
        coming = bool(is_still_to_air(released))
        at_home = bool(home) or (bool(day) and kind == "movie" and tmdb_id in home_dated)
        cards.setdefault(
            key,
            {
                "key": key,
                "ref": f"tmdb-{key}",
                "held_ref": ref,
                "kind": "movie" if kind == "movie" else "show",
                "title": request.title,
                "year": details.get("year"),
                "poster_url": details.get("poster_url"),
                "download_state": None,
                "state": "coming" if coming else "queued",
                "release_date": released if coming else None,
                "comes": date_words(kind, released, at_home=at_home) if coming else None,
                "arrived_at": None,
            },
        )
    return list(cards.values())


def _quick_row(conn: sqlite3.Connection, username: str) -> _Row:
    """A row that asks nobody outside mediaman and leaves how far each title is unsaid."""
    libraries = lib.scanned_library_ids(conn)
    index = catalog.library_index(conn, None, libraries, lib.library_movies, lib.library_shows)
    held = asked.held_library(conn, username, libraries, index)
    fields = held_fields(conn, username, libraries)
    return _Row(conn, username, libraries, held, catalog.download_view(), fields, None)


@dataclass(slots=True)
class _Row:
    conn: sqlite3.Connection
    username: str
    libraries: list[str]
    held: asked.Held
    view: catalog.DownloadView
    fields: Callable[[str | None], dict[str, object]]
    #: The list of downloads, which says how far each has come; None leaves that unsaid.
    listed: Callable[[], titles.Built] | None
    now: datetime = field(default_factory=now_utc)
    #: The kinds of title the engine was asked about.
    asked_of: set[str] = field(default_factory=set)
    #: The state of the card each request gave, None where it gave none.
    shown: dict[asked.Request, str | None] = field(default_factory=dict)
    #: The requests of each library title they name, by its ref.
    titled: dict[str, list[asked.Request]] = field(default_factory=dict)
    # Of the engine: each title's name and year, and the day each film comes out.
    _titles: dict[tuple[str, int], engine_api.Title | None] = field(default_factory=dict)
    _home_dated: set[int] | None = None

    def items(
        self, requests: Sequence[asked.Request], arrived: Collection[str] = ()
    ) -> list[dict[str, Any]]:
        """A card per title, in the best state of any of its requests; of the titles *arrived*,
        which the page already shows as there, in that of what is still to come."""
        known = [self._with_ids(r) for r in requests]
        self.view.prime((r.kind, r.tmdb_id) for r in known if r.kind and r.tmdb_id)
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
        coming: dict[str, datetime] = {}
        self.shown.clear()
        self.titled.clear()
        for asked_for, request, title, ref in zip(requests, known, titles, refs, strict=True):
            if ref is not None:
                self.titled.setdefault(ref, []).append(request)
            item = self._item(request, title, ref, request in over)
            if item is not None:
                items.append(item)
                if _is_coming_in(item, request.asked_at, self.now):
                    coming[item["key"]] = max(request.asked_at, coming.get(item["key"], _LONG_AGO))
            # Missing while its service does not answer, it may still be on its way.
            if item or ref or (request.kind and self.view.answers_for(request.kind)):
                self.shown[asked_for] = item["state"] if item else self.shown.get(asked_for)
        # A title may be known by its own ref in one request and by TMDB's in another.
        shown: set[str] = set()
        unique = []
        to_come = {i["key"] for i in items if i["state"] != "ready"}
        there = [i for i in items if i["state"] == "ready" and i["held_ref"] in arrived]
        for item in sorted(
            (i for i in items if i not in there or i["key"] not in to_come), key=_place
        ):
            if not {item["key"], item["ref"]} & shown:
                unique.append(item)
            shown |= {item["key"], item["ref"]}
        # What is coming in stands first, the last asked for before the others.
        unique.sort(key=lambda i: coming.get(i["key"], _LONG_AGO), reverse=True)
        self._set_plays([i for i in unique[:_LIMIT] if i["state"] == "ready"])
        return unique

    def is_held(self, request: asked.Request) -> bool:
        """Whether the library has what was asked for, or some of it."""
        request = self._with_ids(request)
        title = self._title_of(request)
        return title is not None and self.held.is_there(title, request.season)

    def may_be_held(self, request: asked.Request) -> bool:
        """False where nothing could name a library title for it, told without asking the
        engine about the title."""
        if self.held.ref_of(request) is not None or not request.title:
            return True
        index = self.held.index
        names = index.movies_by_title if request.kind == "movie" else index.shows_by_title
        if catalog.normalise_title(request.title) in names:
            return True
        # A show under another name may still be known by the engine's TVDB id.
        if request.kind != "tv" or not request.tmdb_id:
            return False
        found = self._state_of_show(request.tmdb_id)
        return found is not None and any(s.with_file for s in found.seasons)

    def name_arrivals(
        self, cards: Sequence[dict[str, Any]], requests: Sequence[asked.Request]
    ) -> None:
        """Give each ready card its ``arrivals``, ``arrival`` and ``new_season``, as
        ``ready_cards`` says. *requests* have those of a season that is gone among them."""
        # Seeded from the asks already matched: a read may fail between two looks at one.
        first = {ref: min(r.asked_at for r in mine) for ref, mine in self.titled.items()}
        for r in requests:
            if ref := self._title_of(self._with_ids(r)):
                first[ref] = min(r.asked_at, first.get(ref, r.asked_at))
        shows = {
            card["held_ref"]: self.held.shows[card["held_ref"].partition("-")[2]]
            for card in cards
            if card["kind"] == "show"
        }
        added = lib.season_items(self.conn, [show.key for show in shows.values()])
        # Of each card: its asked seasons that are all here, by Plex's number for each, and the
        # asks that cover each; a film, and the title of a show, stand under None.
        plans = []
        for card in cards:
            mine = self.titled[card["held_ref"]]
            show = shows.get(card["held_ref"])
            present: dict[int, int] = {}
            if show is not None:
                wanted = {r.season for r in mine}
                there = self.held.seen_shows.get(show.key, lib.ShowSeen()).seasons
                asked_id = next((r.tmdb_id for r in mine if r.tmdb_id), None)
                present = {
                    n: item
                    for n, item in added.get(show.key, {}).items()
                    if n in there
                    and (None in wanted or n in wanted)
                    and self._held_state(replace(mine[0], kind="tv", season=n, tmdb_id=asked_id))[1]
                    is None
                }
            covering: dict[int | None, list[asked.Request]] = {
                n: [r for r in mine if r.season in (None, n)] for n in present
            }
            plans.append((card, show, present, covering or {None: mine}))
        deleted = asked.is_over(
            self.conn,
            self.username,
            [replace(r, season=n) for *_, c in plans for n, asks in c.items() for r in asks],
            plays=False,
        )
        for card, show, present, covering in plans:
            # An ask from before the season was deleted says nothing of what came since.
            since = {
                n: min(
                    r.asked_at
                    for r in [r for r in asks if replace(r, season=n) not in deleted] or asks
                )
                for n, asks in covering.items()
            }
            # By the library's own ids, which no state of the engine changes.
            tmdb_id = (
                show.tmdb_id
                if show is not None
                else self.held.movies[card["held_ref"].partition("-")[2]].tmdb_id
            )
            name = f"{'movie' if show is None else 'tv'}-{tmdb_id}" if tmdb_id else card["key"]
            card["new_season"] = None
            if show is None:
                card["arrival"] = f"{name}@{since[None].isoformat()}"
                card["arrivals"] = {card["arrival"]: None}
                continue
            # The title's own name, which no season's going makes new.
            card["arrival"] = f"{name}@{first[card['held_ref']].isoformat()}"
            card["arrivals"] = {card["arrival"]: None}
            there = self.held.seen_shows.get(show.key, lib.ShowSeen()).seasons
            latest = max(present, key=present.__getitem__, default=None)
            # Seasons come out in turn: none before one that was out already came out since.
            later = True
            for season in sorted(present, reverse=True):
                say = not there[season].watched and (
                    any(r.season == season for r in covering[season])
                    # The first season here is part of the show as it came.
                    or (
                        later
                        and season > min(there)
                        and (later := self._aired_after(tmdb_id, season, since[season]))
                    )
                )
                named = f"{name}:s{season}@{since[season].isoformat()}"
                card["arrivals"][named] = season if say else None
                if season == latest:
                    card["arrival"] = named
                    card["new_season"] = season if say else None

    def _state_of_show(self, tmdb_id: int) -> engine_api.TitleState | None:
        if not isinstance(self.view, catalog.EngineView):
            return None
        return self.view.title_state("tv", tmdb_id)

    def _aired_after(self, tmdb_id: int | None, season: int, since: datetime) -> bool:
        """Whether season *season* first aired after *since*, as far as the engine knows."""
        if not isinstance(self.view, catalog.EngineView) or not tmdb_id:
            return False
        if self._state_of_show(tmdb_id) is None:
            return False
        try:
            listed = self.view.engine.episodes(engine_api.TitleKey("tv", tmdb_id), season)
        except (engine_api.EngineError, ValueError):
            return False
        aired = min((e.air_date for e in listed if e.air_date), default=None)
        return aired is not None and aired > since.date()

    def _set_plays(self, ready: Sequence[dict[str, Any]]) -> None:
        """Say where each ready card's poster's ``play`` goes."""
        refs = [item["held_ref"].partition("-") for item in ready]
        shows = [self.held.shows[key] for kind, _, key in refs if kind != "movie"]
        plays = _show_plays(self.conn, self.username, self.libraries, shows, self.held.seen_shows)
        for item, (kind, _, key) in zip(ready, refs, strict=True):
            if kind != "movie":
                item["play"] = plays[key]
            elif lost.cannot_play(self.conn, "movie", item["tmdb_id"]):
                item["play"] = None
            else:
                item["play"] = play_href(key, resume=True)

    def _with_ids(self, request: asked.Request) -> asked.Request:
        """*request* with the TMDB id of its TVDB one, where it lacks it."""
        if request.tmdb_id or not request.tvdb_id:
            return request
        return replace(request, tmdb_id=self.view.tmdb_id_for_tvdb(request.tvdb_id))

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
                self.view,
                year=year if isinstance(year, int) else None,
                tvdb_id=request.tvdb_id,
            )
        return ref if ref and self.held.is_there(ref, None) else None

    def _item(
        self, request: asked.Request, title: str | None, ref: str | None, over: bool
    ) -> dict[str, Any] | None:
        if ref is not None:
            if over or self.held.is_watched(ref, request.season):
                return None
            return self._held_card(request, ref)
        if request.kind and not request.tmdb_id and isinstance(self.view, catalog.EngineView):
            if over:
                return None
            return {**self._requested_card(request, request.kind), "held_ref": title}
        if request.kind is None or not request.tmdb_id:
            return None
        self.asked_of.add(request.kind)
        state, release_date, brought = self._on_its_way(request, request.tmdb_id)
        # Of a show, what is not out yet is none of what was deleted or played.
        if state is None or (over and (request.kind == "movie" or state != "coming")):
            return None
        # As of any title of a library that is not ticked, there is nothing to show.
        if asked.only_unticked(self.conn, request):
            return None
        item = self._on_its_way_card(
            request, request.kind, request.tmdb_id, state, release_date, brought
        )
        return {**item, "held_ref": title}

    def _held_card(self, request: asked.Request, ref: str) -> dict[str, Any]:
        """The card of what the library holds some of: ready by the rule the ready mail goes by,
        saying how many episodes are where some were stopped; while the engine brings more that
        the rule waits for, on its way."""
        note, coming = self._held_state(request)
        if coming is not None and request.tmdb_id:
            card = self._on_its_way_card(request, "tv", request.tmdb_id, *coming)
            return {**card, "held_ref": ref}
        card = self._ready(ref, request)
        return {**card, "ready_note": note} if note else card

    def _held_state(
        self, request: asked.Request
    ) -> tuple[str | None, tuple[State, datetime | None, str | None] | None]:
        """Of a title, or a season, that the library holds some of: what its ready card says
        beside it, and, where the engine brings more that the ready rule waits for, how that
        stands, as ``_on_its_way`` says it."""
        tmdb_id = request.tmdb_id
        if request.kind != "tv" or not tmdb_id:
            return "", None
        found = self._state_of_show(tmdb_id)
        note = catalog.ready_note(found, request.season) if found is not None else ""
        if note is None:
            self.asked_of.add("tv")
            state, release_date, brought = self._on_its_way(request, tmdb_id)
            if state in ("downloading", "queued", "coming"):
                return note, (state, release_date, brought)
        return note, None

    def _entry(self, kind: str, tmdb_id: int) -> Mapping[str, Any]:
        """The engine's name and year of the title; empty where it has none."""
        if not isinstance(self.view, catalog.EngineView):
            return {}
        title = self._title(self.view, kind, tmdb_id)
        return {"title": title.name, "year": title.year} if title is not None else {}

    def _title(self, view: catalog.EngineView, kind: str, tmdb_id: int) -> engine_api.Title | None:
        """The engine's title, asked once a row."""
        if (kind, tmdb_id) not in self._titles:
            try:
                title = view.engine.title_for("movie" if kind == "movie" else "tv", tmdb_id=tmdb_id)
            except engine_api.EngineError:
                title = None
            self._titles[kind, tmdb_id] = title
        return self._titles[kind, tmdb_id]

    def _on_its_way(
        self, request: asked.Request, tmdb_id: int
    ) -> tuple[State | None, datetime | None, str | None]:
        """The state of a title the library lacks some of, when one that is not out is, and what
        its download does. None when nothing fetches it: cancelled, given up on or deleted."""
        view = self.view
        kind = "movie" if request.kind == "movie" else "tv"
        found = view.title_state(kind, tmdb_id) if isinstance(view, catalog.EngineView) else None
        if found is None or not isinstance(view, catalog.EngineView):
            return None, None, None
        brought = view.brought(kind, tmdb_id, request.season if kind == "tv" else None)
        if brought in _FETCHED:
            return "downloading", None, brought
        if brought is None and not _still_wanted(found, request.season):
            return (
                ("arriving" if self._just_came(view, request, kind, tmdb_id) else None),
                None,
                None,
            )
        if kind == "movie":
            title = self._title(view, "movie", tmdb_id)
            today = self.now.date()
            if title is None or film_out(title, today):
                return "queued", None, None
            day = title.release_date
            return "coming", datetime.combine(day, time(), UTC) if day else None, None
        coming, airs = catalog.still_to_air(found.seasons, request.season)
        if not coming:
            return "queued", None, None
        return "coming", datetime.combine(airs, time(), UTC) if airs else None, None

    def _just_came(
        self,
        view: catalog.EngineView,
        request: asked.Request,
        kind: str,
        tmdb_id: int,
        within: timedelta = _LISTED_WITHIN,
    ) -> bool:
        """Whether Plex may still be about to list what the engine has. A mail still owed is no
        sign of it: one of a title that was stopped stays open too."""
        key = engine_api.TitleKey("movie" if kind == "movie" else "tv", tmdb_id)
        try:
            files = view.engine.files_of(key, request.season if kind == "tv" else None)
        except (engine_api.EngineError, ValueError):
            files = ()
        return bool(files) and self.now - max(f.imported_at for f in files) <= within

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

    def _percent(self, kind: asked.Kind, tmdb_id: int, season: int | None) -> int | None:
        """How far the title, or its season *season*, has come, as the list of downloads says."""
        if self.listed is None:
            return None
        found = self.listed()
        key = f"{'movie' if kind == 'movie' else 'tv'}-{tmdb_id}"
        if kind == "tv" and season is not None:
            part = titles.parts(found, key).get(season, {})
            return cast("int | None", part.get("percent"))
        return next((r.item["percent"] for r in found.rows if r.item["key"] == key), None)

    def _comes(self, kind: str, tmdb_id: int, release_date: datetime | None) -> str:
        if self._home_dated is None:
            from mediaman.domain.engine.metadata.refresh import home_dated_films

            self._home_dated = home_dated_films(self.conn)
        day = release_date.date() if release_date else None
        at_home = kind == "movie" and tmdb_id in self._home_dated
        return date_words(kind, day, at_home=at_home)

    def _on_its_way_card(
        self,
        request: asked.Request,
        kind: asked.Kind,
        tmdb_id: int,
        state: State,
        release_date: datetime | None,
        brought: str | None,
    ) -> dict[str, Any]:
        entry = self._entry(kind, tmdb_id)
        details = catalog.held_details(kind, tmdb_id) or {}
        year = entry.get("year") or details.get("year")
        pct = (
            self._percent(kind, tmdb_id, request.season) if brought == ACTION_DOWNLOADING else None
        )
        ref = f"tmdb-{kind}-{tmdb_id}"
        says = self.view.says(kind, tmdb_id)
        line = says["text"] if says else None
        # Past the time Plex takes to list it, it is said as the title's own page says it.
        engine_view = self.view if isinstance(self.view, catalog.EngineView) else None
        if (
            state == "arriving"
            and engine_view
            and not self._just_came(engine_view, request, kind, tmdb_id, titles.LISTED_WITHIN)
        ):
            line = unplayed_words("unlisted", kind)
        return {
            **catalog.discover_card(
                ref=ref,
                kind="movie" if kind == "movie" else "show",
                title=str(entry.get("title") or request.title),
                year=year if isinstance(year, int) else None,
                poster_url=details.get("poster_url"),
                rating=None,
                library_ref=None,
                download_state=brought,
                download_pct=pct,
            ),
            **self.fields(None),
            "tmdb_id": tmdb_id,
            "key": _key(kind, tmdb_id, ref),
            "subtitle": None,
            "state": state,
            "started": False,
            "arrived_at": None,
            "release_date": release_date.date().isoformat() if release_date else None,
            "comes": self._comes(kind, tmdb_id, release_date) if state == "coming" else None,
            "says": line,
        }


def _show_plays(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    shows: Sequence[lib.LibraryShow],
    counted: Mapping[str, lib.ShowSeen],
) -> dict[str, str | None]:
    """By show key, where the main button of each show's title page goes, chosen by the page's
    own rule from the episodes the last scan lists, so that the row asks Plex nothing; None
    with none. Each thing is read for all the shows at once."""
    if not shows:
        return {}
    keys = [show.key for show in shows]
    listed_of = asked.listed_episodes(conn, keys)
    progress_of = progress_of_shows(conn, username, keys)
    covered = seen_titles.covered_seasons(conn, username, libraries)
    tmdb_ids = held_show_tmdb_ids(conn, shows)
    kept_of = kept_places_of(conn, username, [(s.tvdb_id, tmdb_ids[s.key]) for s in shows])
    found: dict[str, str | None] = {}
    for show, kept in zip(shows, kept_of, strict=True):
        progress = seen_titles.with_covered(
            conn, username, libraries, show.key, progress_of[show.key], covered
        )
        href = _show_play(listed_of[show.key], progress, kept, show, counted)
        for season, number, key in listed_of[show.key]:
            if href and href.split("?")[0] == play_href(key):
                if lost.cannot_play(conn, "tv", tmdb_ids[show.key], season, number):
                    href = None
                break
        found[show.key] = href
    return found


def _show_play(
    listed_keys: Sequence[tuple[int, int, str]],
    progress: dict[str, WatchProgress],
    kept: Mapping[tuple[int, int], KeptProgress],
    show: lib.LibraryShow,
    counted: Mapping[str, lib.ShowSeen],
) -> str | None:
    placed: dict[str, SimpleNamespace] = {}
    episodes: dict[str, list[PlexEpisode]] = {}
    for season, number, key in listed_keys:
        placed[key] = SimpleNamespace(parent_index=season, index=number)
        if season > 0:
            episode = PlexEpisode(key, number, "", 0, None, season_index=season)
            episodes.setdefault(str(season), []).append(episode)

    def get_item(rating_key: str) -> SimpleNamespace:
        if rating_key not in placed:
            raise PlexItemNotFound(rating_key)
        return placed[rating_key]

    for season_key, listed in episodes.items():
        _with_kept(progress, kept, listed, int(season_key), show.key)
    seasons = [
        PlexSeason(season_key, int(season_key), "", episode_count=len(listed))
        for season_key, listed in episodes.items()
    ]
    # The rule reads no more of Plex and of its show than these two.
    primary, _season = _primary_episode(
        cast(PlexWatch, SimpleNamespace(get_item=get_item)),
        cast(PlexShow, SimpleNamespace(seasons=seasons)),
        progress,
        episodes.__getitem__,
        "",
        counted.get(show.key),
    )
    return primary["href"] if primary else None


def _is_coming_in(item: Mapping[str, Any], asked_at: datetime, now: datetime) -> bool:
    """Whether the card is of what arrives now, or was asked for so lately that it may at any
    moment."""
    if item["state"] == "queued":
        return now - asked_at <= _JUST_ASKED
    return item["state"] == "arriving" or (
        item["state"] == "downloading"
        and item["download_state"] in (ACTION_DOWNLOADING, ACTION_QUEUED)
    )


def _still_wanted(found: engine_api.TitleState, number: int | None) -> bool:
    """Whether more of the title, or of its season, is still to come, though nothing brings it."""
    if number is None:
        return found.status is engine_api.TitleStatus.QUEUED
    season = next((s for s in found.seasons if s.number == number), None)
    if season is None or catalog.season_held(season):
        return False
    # Partly stopped, with some of it here and nothing missing: nothing of it is on its way.
    return season.active and not (season.stopped and season.with_file and not season.missing)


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
