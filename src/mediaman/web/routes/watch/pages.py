"""The Watch pages: the browse page, a show, a movie and the player.

Rows come from what the library sync stored; a show's seasons and episodes,
an item's details and the next episode come live from Plex. Every page
refuses (404) an id outside the scanned libraries, for admins and viewers
alike. Plex failures become the page's ``watch_error`` ("not_set_up" or
"unreachable"), never a Plex address or a stack trace.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, wait
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Annotated, Any, Concatenate, ParamSpec, TypeVar, cast
from urllib.parse import parse_qsl, quote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.ai.search.taste import search_taste
from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import strip
from mediaman.domain.downloads import titles as downloads_titles
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.domain.library.following import NOT_KNOWN, NotKnown, missing_after
from mediaman.domain.library.metadata.plex_quality import quality_rows
from mediaman.domain.library.metadata.plex_watch import (
    PlexEpisode,
    PlexError,
    PlexItem,
    PlexItemNotFound,
    PlexNotConfigured,
    PlexSeason,
    PlexShow,
    PlexUnavailable,
    PlexWatch,
    is_in_libraries,
)
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions import lost
from mediaman.domain.tv.players import get_players
from mediaman.platform.http import SafeHTTPClient, SafeHTTPError, allowed_outbound_hosts
from mediaman.platform.idle_pool import IdlePool
from mediaman.shared.scrub_filter import register_secret
from mediaman.shared.settings_reader import get_bool_setting, get_string_setting, plex_is_configured
from mediaman.shared.time import now_utc, parse_iso_strict_utc
from mediaman.shared.title_path import title_path
from mediaman.shared.title_states import unplayed_words
from mediaman.web.repository import asked as asked_repo
from mediaman.web.repository import recommended_visits as visits
from mediaman.web.repository import search_assist as assist_repo
from mediaman.web.repository import seen_titles
from mediaman.web.repository import tv as tvs
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository import watch_together as together
from mediaman.web.repository.asked import has_any
from mediaman.web.repository.avatars import avatar_urls
from mediaman.web.repository.library_query import count_titles
from mediaman.web.repository.season_requests import seasons_gone, show_ids
from mediaman.web.repository.watch_progress import (
    MIN_RESUME_SECONDS,
    ContinueCard,
    WatchProgress,
    continue_watching,
    get_progress,
    kept_place_by_tmdb_id,
    kept_show_places,
    seen_movies,
    show_progress,
)
from mediaman.web.routes.downloads_strip import add_listed, list_keys_of, payload_for
from mediaman.web.routes.poster.title_art import title_art
from mediaman.web.routes.watch import all_titles, list_page, ratings_warm
from mediaman.web.routes.watch.card_marks import scored, title_key, tmdb_ref
from mediaman.web.routes.watch.library_order import library_page
from mediaman.web.routes.watch.title_seasons import seasons_on_card

router = APIRouter()

T = TypeVar("T")
P = ParamSpec("P")

# Items added within this many days make up the Recently added row.
RECENT_DAYS = 30
# Titles of a library row the page draws at first; the rest come from the row's own route.
ROW_PAGE_SIZE = 30

# How many a library row shows at first when it is opened as a grid (?all=).
GRID_PAGE_SIZE = 60

# All titles, which the rows of the library open too, each with its own filter.
_LIBRARY_TITLE = "All titles"
_LIBRARY_GRIDS = ("library", "movies", "tv", "anime")

# The rows that load after the page, so do their grids.
_RECOMMENDED_ROW = ("recommended", "Recommended for you")
_ASKED_ROW = ("asked", "You asked for")
# The Continue watching row stops filling at this many cards, and a page load spends at most
# this many Plex HTTP calls on it however long the person's history is.
_CONTINUE_LIMIT = 20
# Up next leaves out a film opened for under this share of it, or left a month, and a show left
# three weeks.
_FILM_OPENED = 0.01
_FILM_QUIET = timedelta(days=30)
_SHOW_QUIET = timedelta(days=21)
# The home's lead: what came in or was played within a day is told first, a request that came
# in within three days before what is merely in progress.
_LEAD_JUST = timedelta(days=1)
_LEAD_RECENT = timedelta(days=3)
_PLEX_LOOKUP_BUDGET = 60
# next_episode() makes up to four Plex calls (the episode, its season, the show's seasons, the
# next season), get_show() three; each is charged the worst case.
_NEXT_EPISODE_COST = 4
_SHOW_COST = 3
# How long an answer about what follows an episode is reused, so a finished show does not cost
# Plex calls on every load while a newly added episode still shows up within minutes.
_NEXT_EPISODE_TTL_S = 300.0
_NEXT_EPISODE_CACHE_MAX = 500
# Next episodes by episode key, seasons of shows and episodes of seasons by prefixed key.
_next_episode_cache: dict[str, tuple[float, Any]] = {}
# How long a good reachability answer is reused when a page load makes no other Plex call.
_REACHABLE_TTL_S = 30.0
# A Plex that failed is not tried again for this long, so loads in between do not each wait out
# its connect timeout.
_UNREACHABLE_TTL_S = 10.0
# Positive: Plex answered, good until then. Negative: Plex failed, skipped until its negation.
_reachable_until = [0.0]
# The Continue watching episodes are read from Plex together on these threads.
_EPISODE_READS = IdlePool(8, "watch-episode")
_KEY_RE = re.compile(r"[0-9]{1,18}")
# The only places the player's Back may return to; anything else falls back to the item's own page.
# Watch's old address is still read, as a way back saved before Watch moved to the root.
_ORIGIN_RE = re.compile(
    r"/(?P<old>watch)?(\?(?P<query>[^#]*))?"
    r"(?P<hash>#title=(movie-[0-9]{1,18}|show-[0-9]{1,18}(&season=[0-9]{1,4})?"
    r"|tmdb-(movie|tv)-[0-9]{1,10}|(rec|pick)-[0-9]{1,10}))?"
    r"|/watch/show/[0-9]{1,18}(\?season=[0-9]{1,4})?|/watch/movie/[0-9]{1,18}"
)
# The Watch screens with an address of their own a person can play something from.
_PATH_ORIGIN_RE = re.compile(
    r"(?P<path>/(?:show/(?:[a-z0-9-]{0,80}-)?(?:tmdb|rec|pick)?[0-9]{1,18}(?:/season-[0-9]{1,4})?"
    r"|movie/(?:[a-z0-9-]{0,80}-)?(?:tmdb|rec|pick)?[0-9]{1,18}"
    r"|all/[a-z_]{1,40}|genre/[a-z0-9-]{1,40}|person/[0-9]{1,18}(?:-[a-z0-9-]{0,80})?"
    r"|search|downloads|storage(?:/(?:reclaimable|evicted|films|tv|anime|other|activity))?))"
    r"(\?(?P<query>[^#]*))?"
)
_SEASON_RE = re.compile(r"(/season-|[?&]season=)[0-9]+$")
# What a Watch page's own address may carry, and how each value looks.
_ORIGIN_PARAMS = {
    "all": r"[a-z_]{1,40}",
    "view": r"list",
    "genre": r"[a-z0-9-]{1,40}",
    "person": r"[0-9]{1,18}",
    "like": r"(movie|show)-[0-9]{1,18}|tmdb-(movie|tv)-[0-9]{1,10}",
    "type": r"[a-z_]{1,20}",
    "sort": r"[a-z_]{1,20}",
    "where": r"[a-z]{1,20}",
    "decade": r"(19|20)[0-9]0s",
    "page": r"[0-9]{1,9}",
    "per_page": r"[0-9]{1,9}",
}
_ORIGIN_FIELDS_MAX = 50
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
# A search typed into the page's field is never this long; a longer ?q= is cut.
_QUERY_MAX = 200


def read_plex_credentials(conn: sqlite3.Connection, secret_key: str) -> tuple[str, str] | None:
    """Return the stored ``(plex_url, plex_token)``, or None when either is missing. The token
    is kept out of the logs from here on."""
    url = get_string_setting(conn, "plex_url")
    token = get_string_setting(conn, "plex_token", secret_key=secret_key)
    if not url or not token:
        return None
    register_secret(token)
    return url, token


def open_plex(
    request: Request, conn: sqlite3.Connection, *, timeout: tuple[float, float] | None = None
) -> PlexWatch:
    """A PlexWatch for the configured server, waiting *timeout* where given rather than its own;
    raises PlexNotConfigured when it is not set up."""
    creds = read_plex_credentials(conn, request.app.state.config.secret_key)
    if creds is None:
        raise PlexNotConfigured("Plex is not set up")
    hosts = allowed_outbound_hosts(conn)
    if timeout is None:
        return PlexWatch(*creds, allowed_hosts=hosts)
    return PlexWatch(*creds, http=SafeHTTPClient(default_timeout=timeout, allowed_hosts=hosts))


def plex_error_code(exc: PlexError) -> str:
    return "not_set_up" if isinstance(exc, PlexNotConfigured) else "unreachable"


def is_valid_key(key: str) -> bool:
    return bool(_KEY_RE.fullmatch(key))


def poster_url(key: str) -> str:
    return f"/api/poster/{key}"


def can_download() -> dict[str, bool]:
    """Whether films and shows can be downloaded: the engine fetches both while it is on."""
    on = engine_mode() == "on"
    return {"movie": on, "show": on}


def safe_origin(value: str | None) -> str | None:
    """*value* when it is one of the Watch pages a person can come from, without what such a
    page's address does not carry; else None."""
    if value is None:
        return None
    at = _PATH_ORIGIN_RE.fullmatch(value)
    if at is not None:
        query = _origin_query(at["query"]) if at["query"] is not None else ""
        return None if query is None else at["path"] + query
    match = _ORIGIN_RE.fullmatch(value)
    if match is None:
        return None
    if match["query"] is None:
        return "/" + value[len("/watch") :] if match["old"] else value
    query = _origin_query(match["query"])
    return None if query is None else f"/{query}{match['hash'] or ''}"


def _origin_query(query: str) -> str | None:
    """What of *query* a Watch page's address carries, as "?..." or ""; None when it holds a
    control character or too many fields."""
    try:
        pairs = parse_qsl(query, max_num_fields=_ORIGIN_FIELDS_MAX)
    except ValueError:
        return None
    kept: dict[str, str] = {}
    for key, given in pairs:
        if _CONTROL_RE.search(key + given):
            return None
        # Cut as the page cuts it; of two of a kind the page reads the first.
        value = given[:_QUERY_MAX] if key == "q" else given
        if key not in kept and (
            key == "q" or re.fullmatch(_ORIGIN_PARAMS.get(key, r"(?!)"), value)
        ):
            kept[key] = value
    return f"?{urlencode(kept)}" if kept else ""


def _banner_art(key: str) -> dict[str, str]:
    """The banner's pictures, in the order a title's details try them: its own backdrop, then
    TMDB's, then the poster as a poster."""
    art = title_art(key)
    return {**art, "next_backdrop_url": f"{art['backdrop_url']}&source=tmdb"}


def play_href(rating_key: str, *, resume: bool = False, origin: str | None = None) -> str:
    params = ["resume=1"] if resume else []
    if origin:
        params.append(f"from={quote(origin, safe='')}")
    return f"/watch/play/{rating_key}" + (f"?{'&'.join(params)}" if params else "")


def _origin_for(origin: str | None, episode: PlexEpisode) -> str | None:
    """*origin*, with a show page's season changed to the one *episode* is in."""
    if origin and episode.season_index is not None:
        return _SEASON_RE.sub(rf"\g<1>{episode.season_index}", origin)
    return origin


def episode_label(season: int | None, episode: int | None) -> str:
    if season is None:
        return f"E{episode or 0}"
    return f"S{season} · E{episode or 0}"


def _minutes(seconds: float) -> int | None:
    return round(seconds / 60) or None


def resumable(progress: WatchProgress | None) -> bool:
    return (
        progress is not None and not progress.watched and progress.position_s > MIN_RESUME_SECONDS
    )


def duration_text(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def progress_fields(progress: WatchProgress) -> tuple[int | None, int | None]:
    """(progress percent, minutes left) for an item in progress."""
    if progress.duration_s <= 0:
        return None, None
    pct = min(99, max(1, int(progress.position_s * 100 / progress.duration_s)))
    left = max(1, math.ceil((progress.duration_s - progress.position_s) / 60))
    return pct, left


def card(
    kind: str,
    title: str,
    subtitle: str,
    poster: str,
    href: str,
    *,
    progress_pct: int | None = None,
    minutes_left: int | None = None,
    watched: bool = False,
    mark: tuple[str, str] | None = None,
    dismiss_ref: str | None = None,
    title_fields: Mapping[str, object] | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """One card; *mark* is the (kind, key) its Watched toggle marks, *title_fields* is
    ``_title_fields`` of the film or show, and *ref* the title a card that opens one (not one
    that plays) opens."""
    mark_kind, mark_key = mark or (None, None)
    return {
        "kind": kind,
        "title": title,
        "subtitle": subtitle,
        "poster_url": poster,
        "href": href,
        "ref": ref,
        "progress_pct": progress_pct,
        "minutes_left": minutes_left,
        "watched": watched,
        "mark_kind": mark_kind,
        "mark_key": mark_key,
        "dismiss_ref": dismiss_ref,
        # Whom the person watches it with: Continue watching alone says so.
        "together": None,
        **(title_fields or {"tmdb_ref": None, "level": None}),
    }


def _title_fields(
    marks: seen_titles.PersonMarks, title: lib.LibraryMovie | lib.LibraryShow | None
) -> dict[str, object]:
    """What a library title's card is rated by, and how this person rated it."""
    key = title_key(
        "movie" if isinstance(title, lib.LibraryMovie) else "tv", title.tmdb_id if title else None
    )
    ref = tmdb_ref(key)
    if title is not None:
        # The card names no year, which tells OMDb's titles of one name apart.
        ratings_warm.want([{"tmdb_ref": ref, "title": title.title, "year": title.year}])
    return {"tmdb_ref": ref, "level": marks.levels.get(key) if key else None}


def movie_subtitle(movie: lib.LibraryMovie) -> str:
    return f"Movie · {movie.year}" if movie.year else "Movie"


def movie_card(
    movie: lib.LibraryMovie,
    *,
    watched: bool = False,
    progress_pct: int | None = None,
    title_fields: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    return card(
        "movie",
        movie.title,
        movie_subtitle(movie),
        poster_url(movie.key),
        title_path(f"movie-{movie.key}", movie.title, year=movie.year),
        watched=watched,
        progress_pct=progress_pct,
        mark=("movie", movie.key),
        title_fields=title_fields,
        ref=f"movie-{movie.key}",
    )


def show_subtitle(show: lib.LibraryShow, seen: lib.ShowSeen | None = None) -> str:
    parts = ["Anime" if show.anime else "TV"]
    if count := seasons_on_card(show.seasons, show.tmdb_id):
        parts.append("1 season" if count == 1 else f"{count} seasons")
    if seen is not None and seen.left:
        parts.append(f"{seen.left} left")
    return " · ".join(parts)


def show_card(
    show: lib.LibraryShow,
    seen: lib.ShowSeen | None = None,
    title_fields: Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """A show's card; *seen* is how much of it this person has seen."""
    return card(
        "show",
        show.title,
        show_subtitle(show, seen),
        poster_url(show.key),
        title_path(f"show-{show.key}", show.title),
        watched=seen is not None and seen.watched,
        mark=("show", show.key),
        title_fields=title_fields,
        ref=f"show-{show.key}",
    )


def show_cards(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    shows: list[lib.LibraryShow],
    marks: seen_titles.PersonMarks,
) -> list[dict[str, Any]]:
    """Show cards marked with what this person has seen of each."""
    seen = lib.show_seen(conn, username, libraries)
    return [show_card(s, seen.get(s.key), _title_fields(marks, s)) for s in shows]


def movie_cards(
    conn: sqlite3.Connection,
    username: str,
    movies: list[lib.LibraryMovie],
    marks: seen_titles.PersonMarks,
    covered: set[str],
) -> list[dict[str, Any]]:
    """Movie cards marked with this person's Watched state; *covered* is the films their marks
    of titles cover."""
    progress = get_progress(conn, username, [m.key for m in movies])
    return [
        movie_card(
            m,
            watched=is_seen(progress, m.key) or m.key in covered,
            progress_pct=(
                progress_fields(progress[m.key])[0] if resumable(progress.get(m.key)) else None
            ),
            title_fields=_title_fields(marks, m),
        )
        for m in movies
    ]


def title_cards(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    titles: Sequence[lib.LibraryMovie | lib.LibraryShow],
    now: datetime,
) -> list[dict[str, Any]]:
    """The cards of library *titles*, in their order."""
    movies = [t for t in titles if isinstance(t, lib.LibraryMovie)]
    shows = [t for t in titles if isinstance(t, lib.LibraryShow)]
    marks = seen_titles.person_marks(conn, username)
    cards: dict[lib.LibraryMovie | lib.LibraryShow, dict[str, Any]] = {}
    if movies:
        covered = seen_titles.seen_films(conn, username, libraries)
        films = movie_cards(conn, username, movies, marks, covered)
        cards.update(zip(movies, films, strict=True))
    if shows:
        held = show_cards(conn, username, libraries, shows, marks)
        cards.update(zip(shows, held, strict=True))
    scored(conn, list(cards.values()))
    return [cards[title] for title in titles]


def _render(request: Request, template: str, ctx: dict[str, Any]) -> Response:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(request, template, {"nav_active": "watch", **ctx})


def _is_admin(request: Request, conn: sqlite3.Connection, username: str) -> bool:
    """Whether *username* is an admin; the role the request's own session check already read,
    when that was of this person."""
    if getattr(request.state, "username", None) == username:
        return getattr(request.state, "user_role", None) == "admin"
    return get_user_role(conn, username) == "admin"


def is_seen(progress: Mapping[str, WatchProgress], rating_key: str) -> bool:
    row = progress.get(rating_key)
    return row is not None and row.seen


def _first_unseen(
    seasons: Sequence[PlexSeason],
    episodes_of: Callable[[str], list[PlexEpisode] | None],
    progress: Mapping[str, WatchProgress],
    after: tuple[int, int] = (0, 0),
) -> tuple[PlexSeason, PlexEpisode] | None:
    """The first episode past *after* (season and episode number) this person has not seen,
    reading one season's list at a time. None too when a season on the way cannot be read (its
    list is None): it may hold that episode."""
    for season in seasons:
        if season.index < after[0]:
            continue
        episodes = episodes_of(season.rating_key)
        if episodes is None:
            return None
        for episode in episodes:
            past = season.index > after[0] or episode.index > after[1]
            if past and not is_seen(progress, episode.rating_key):
                return season, episode
    return None


def _next_unwatched(
    plex: _OptionalPlex,
    show_key: str,
    episode_key: str,
    progress: Mapping[str, WatchProgress],
) -> PlexEpisode | None:
    """The first episode after *episode_key* this person has not seen; None if there is none or
    Plex cannot say."""
    episode = plex.next_episode(episode_key)
    if episode is None or not is_seen(progress, episode.rating_key):
        return episode
    found = _first_unseen(
        plex.seasons(show_key),
        plex.season_episodes,
        progress,
        (episode.season_index or 0, episode.index),
    )
    return found[1] if found else None


def _get_item(plex: PlexWatch, rating_key: str) -> PlexItem:
    return plex.get_item(rating_key)


class _Refused(PlexUnavailable):
    """A read turned away by the memory of Plex being down, without asking it."""


def _remember_down(exc: PlexError) -> None:
    """Skip Plex for a few seconds after it could not be reached. An answer with an error
    status says Plex is up, one item failing says nothing of the rest, and a refused read
    never asked."""
    if isinstance(exc, _Refused):
        return
    if plex_error_code(exc) == "unreachable" and not isinstance(exc.__context__, SafeHTTPError):
        _reachable_until[0] = -(time.monotonic() + _UNREACHABLE_TTL_S)


def _read_item(plex: PlexWatch, rating_key: str) -> PlexItem:
    """One queued read: refused at once while Plex is remembered down, so reads that were
    waiting for a thread do not each wait out the connect timeout again."""
    if -_reachable_until[0] > time.monotonic():
        raise _Refused("Plex could not be reached")
    try:
        return plex.get_item(rating_key)
    except PlexItemNotFound:
        raise
    except PlexError as exc:
        _remember_down(exc)
        raise


def _reloading(request: Request) -> bool:
    """Whether the browser is reloading the page, as Try again does."""
    cache = request.headers.get("cache-control", "")
    return "max-age=0" in cache or "no-cache" in cache


class _OptionalPlex:
    """Plex for a page that can be built without it: opened on first use, and after the
    first failure (not set up, unreachable) every later call is skipped and answers None."""

    def __init__(
        self,
        request: Request,
        conn: sqlite3.Connection,
        error: str | None,
        *,
        fresh: bool = False,
    ) -> None:
        if fresh:
            _reachable_until[0] = 0.0
        self._request = request
        self._conn = conn
        self._plex: PlexWatch | None = None
        self._spent = 0
        self._reads: dict[str, Future[PlexItem]] = {}
        self.error = error

    @property
    def exhausted(self) -> bool:
        return self._spent >= _PLEX_LOOKUP_BUDGET

    def _open(self, cost: int) -> PlexWatch | None:
        """Charge *cost* Plex calls and return the client; None when Plex is out of reach or
        the budget is spent."""
        if self.error is not None or self.exhausted:
            return None
        if -_reachable_until[0] > time.monotonic():
            self.error = "unreachable"
            return None
        self._spent += cost
        if self._plex is None:
            try:
                self._plex = open_plex(self._request, self._conn)
            except PlexError as exc:
                self._fail(exc)
                return None
        return self._plex

    def _fail(self, exc: PlexError) -> None:
        self.error = plex_error_code(exc)
        _remember_down(exc)
        for read in self._reads.values():
            read.cancel()

    def read_items(self, keys: Sequence[str]) -> None:
        """Start reading these items from Plex together; item() hands each over later, and
        counts it against the budget then, as a read made in its turn would."""
        plex = self._open(0) if keys else None
        if plex is None:
            return
        for key in keys[: _PLEX_LOOKUP_BUDGET - self._spent]:
            self._reads[key] = _EPISODE_READS.submit(_read_item, plex, key)

    def drop_reads(self) -> list[Future[PlexItem]]:
        """Cancel the reads begun by read_items that nothing took; those already under way come
        back, to wait for or leave."""
        reads = list(self._reads.values())
        for read in reads:
            read.cancel()
        self._reads.clear()
        return reads

    def end_reads(self) -> None:
        """Drop the unused reads and wait for those under way: left running after a page that
        failed they would go on asking Plex once it has gone."""
        wait(self.drop_reads())

    def item(self, key: str) -> PlexItem | None:
        """The item *key*, from the read begun by read_items when there is one."""
        read = self._reads.pop(key, None)
        if read is None:
            return self.call(_get_item, key)
        return self.call(lambda _plex: read.result())

    def call(
        self, fn: Callable[Concatenate[PlexWatch, P], T], *args: P.args, **kwargs: P.kwargs
    ) -> T | None:
        plex = self._open(1)
        if plex is None:
            return None
        try:
            return fn(plex, *args, **kwargs)
        except PlexItemNotFound:
            return None
        except PlexError as exc:
            self._fail(exc)
            return None

    def _cached(self, key: str, cost: int, fetch: Callable[[PlexWatch], T]) -> T | None:
        """*fetch*'s answer, reused for a few minutes; a cached answer costs nothing."""
        now = time.monotonic()
        hit = _next_episode_cache.get(key)
        if hit is not None and hit[0] > now:
            return cast(T | None, hit[1])
        plex = self._open(cost)
        if plex is None:
            return None
        answer: T | None
        try:
            answer = fetch(plex)
        except PlexItemNotFound:
            answer = None
        except PlexError as exc:
            self._fail(exc)
            return None
        if len(_next_episode_cache) >= _NEXT_EPISODE_CACHE_MAX:
            _next_episode_cache.clear()
        _next_episode_cache[key] = (now + _NEXT_EPISODE_TTL_S, answer)
        return answer

    def next_episode(self, rating_key: str) -> PlexEpisode | None:
        """The episode after *rating_key*."""
        return self._cached(rating_key, _NEXT_EPISODE_COST, lambda p: p.next_episode(rating_key))

    def seasons(self, show_key: str) -> list[PlexSeason]:
        """The show's regular seasons in order."""
        return (
            self._cached(f"show:{show_key}", _SHOW_COST, lambda p: p.get_show(show_key).seasons)
            or []
        )

    def season_episodes(self, season_key: str) -> list[PlexEpisode] | None:
        """Empty when the season is gone from Plex; None when they cannot be read now."""

        def fetch(plex: PlexWatch) -> list[PlexEpisode]:
            try:
                return plex.get_season_episodes(season_key)
            except PlexItemNotFound:
                return []

        return self._cached(f"season:{season_key}", 1, fetch)

    def check_reachable(self) -> None:
        """When the page made no Plex call, ping Plex so one that is down is still reported.
        A good answer is reused for 30 s, a failure for 10 s."""
        if self.error is not None or self._spent:
            return
        now = time.monotonic()
        if _reachable_until[0] > now:
            return
        self.call(lambda plex: plex.ping())
        if self.error is None:
            _reachable_until[0] = now + _REACHABLE_TTL_S


def _added(value: str) -> datetime:
    return parse_iso_strict_utc(value) or datetime.min.replace(tzinfo=UTC)


def _finds_next(entry: ContinueCard) -> bool:
    """Whether the card is for the episode after the one played, not the one to resume."""
    return entry.find_next or (entry.progress.seen and not resumable(entry.progress))


def gone_quiet(progress: WatchProgress, now: datetime, *, finds_next: bool = False) -> bool:
    """Whether a title the person began has left Up next: a film only opened (under about 1%
    played) or left a month, a show left three weeks."""
    played = _added(progress.updated_at)
    if progress.show_rating_key is not None:
        return now - played > _SHOW_QUIET
    opened = progress.position_s < _FILM_OPENED * progress.duration_s
    if not finds_next and progress.duration_s > 0 and opened:
        return True
    return now - played > _FILM_QUIET


def _continue_watching(
    conn: sqlite3.Connection,
    username: str,
    plex: _OptionalPlex,
    movies: dict[str, lib.LibraryMovie],
    shows: dict[str, lib.LibraryShow],
    marks: seen_titles.PersonMarks,
    *,
    up_next: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """This person's Continue watching cards, and the banner, which stands for the first. With
    *up_next*, the time now, it is the home's Up next: what has gone quiet is left out, and each
    card carries the lead it would make (``lead``) and when it was last played (``played_at``)."""
    cards: list[dict[str, Any]] = []
    banner: dict[str, Any] | None = None

    def lead_of(made: dict[str, Any], progress: WatchProgress) -> None:
        nonlocal banner
        if banner is None:
            banner = made
        if up_next is not None:
            cards[-1]["lead"] = made
            cards[-1]["played_at"] = progress.updated_at

    shared = watched_with(conn, username)
    entries = continue_watching(conn, username)
    plex.read_items(
        [
            e.progress.rating_key
            for e in entries
            if e.progress.show_rating_key in shows and not _finds_next(e)
        ][:_CONTINUE_LIMIT]
    )
    for entry in entries:
        if len(cards) >= _CONTINUE_LIMIT:
            break
        progress = entry.progress
        key = progress.rating_key
        if up_next is not None and gone_quiet(progress, up_next, finds_next=_finds_next(entry)):
            continue
        if progress.show_rating_key is None:
            movie = movies.get(key)
            if movie is None:
                continue
            pct, left = progress_fields(progress)
            left_text = f"{duration_text(left)} left" if left else ""
            away = lost.cannot_play(conn, "movie", movie.tmdb_id)
            if away:
                href = title_path(f"movie-{key}", movie.title, year=movie.year)
                left_text, left = unplayed_words("away", "movie"), None
            else:
                href = play_href(key, resume=True, origin="/")
            cards.append(
                card(
                    "movie",
                    movie.title,
                    " · ".join(p for p in ("Movie", left_text) if p),
                    poster_url(movie.key),
                    href,
                    ref=f"movie-{key}" if away else None,
                    progress_pct=pct,
                    minutes_left=left,
                    mark=("movie", movie.key),
                    dismiss_ref=f"movie-{movie.key}",
                    title_fields=_title_fields(marks, movie),
                )
            )
            cards[-1]["together"] = shared.get(movie.key)
            made = _banner(movie, left_text, pct, href, "movie")
            _mark_banner(made, cards[-1])
            made["dock_line"] = left_text or "Movie"
            if away:
                _cannot_play(cards[-1], made, href)
            lead_of(made, progress)
            continue

        show = shows.get(progress.show_rating_key)
        if show is None:
            continue
        if _finds_next(entry):
            watched = show_progress(conn, username, show.key)
            episode = _next_unwatched(plex, show.key, key, watched)
            if episode is None:
                continue
            label = episode_label(episode.season_index, episode.index)
            away = episode_away(conn, show, episode.season_index, episode.index)
            if away:
                href = _episodes_href(show, episode.season_index)
            else:
                href = play_href(episode.rating_key, origin="/")
            cards.append(
                card(
                    "show",
                    show.title,
                    f"{label} · {unplayed_words('away', 'tv')}" if away else label,
                    poster_url(show.key),
                    href,
                    ref=f"show-{show.key}" if away else None,
                    mark=("episode", episode.rating_key),
                    dismiss_ref=f"show-{show.key}",
                    title_fields=_title_fields(marks, show),
                )
            )
            cards[-1]["together"] = shared.get(show.key)
            line = _episode_line(episode.season_index, episode.index, episode.title)
            made = _banner(show, line, None, href, "show")
            _mark_banner(made, cards[-1])
            made["primary"]["label"] = "Play"
            made["line_short"] = label
            made["episodes_href"] = _episodes_href(show, episode.season_index)
            made["dock_line"] = " · ".join(p for p in (label, episode.title) if p)
            if away:
                _cannot_play(cards[-1], made, href, label)
            lead_of(made, progress)
            continue

        item = plex.item(key)
        if item is None and plex.error is None and not plex.exhausted:
            continue  # the episode is gone from Plex
        pct, left = progress_fields(progress)
        left_text = f"{duration_text(left)} left" if left else ""
        label = episode_label(item.parent_index, item.index) if item else ""
        away = item is not None and episode_away(conn, show, item.parent_index, item.index)
        if item is not None and away:
            href = _episodes_href(show, item.parent_index)
            left_text, left = unplayed_words("away", "tv"), None
        else:
            href = play_href(key, resume=True, origin="/")
        cards.append(
            card(
                "show",
                show.title,
                " · ".join(p for p in (label, left_text) if p),
                poster_url(show.key),
                href,
                ref=f"show-{show.key}" if away else None,
                progress_pct=pct,
                minutes_left=left,
                mark=("episode", key),
                dismiss_ref=f"show-{show.key}",
                title_fields=_title_fields(marks, show),
            )
        )
        cards[-1]["together"] = shared.get(show.key)
        if item is not None:
            line = _episode_line(item.parent_index, item.index, item.title)
            line = " · ".join(p for p in (line, left_text) if p)
            line_short = " · ".join(p for p in (label, left_text) if p)
            episodes_href = _episodes_href(show, item.parent_index)
        else:
            line = line_short = left_text
            episodes_href = _episodes_href(show, None)
        made = _banner(show, line, pct, href, "show")
        _mark_banner(made, cards[-1])
        made["line_short"] = line_short
        made["episodes_href"] = episodes_href
        made["dock_line"] = " · ".join(p for p in (label, item.title if item else left_text) if p)
        if away:
            _cannot_play(cards[-1], made, href, label)
        lead_of(made, progress)
    return cards, banner


_CANNOT_PLAY = "This can’t be played right now."


def _cannot_play(of: dict[str, Any], banner: dict[str, Any], href: str, episode: str = "") -> None:
    """Have the card *of* and its *banner* lead to the title's page at *href*, and say that
    what they stand for cannot be played while its disk is away."""
    # The TV's cards play by the title's key unless told not to.
    of["away"] = True
    banner["primary"] = {"label": "Details", "href": href, "away": True}
    banner["line"] = banner["line_short"] = " · ".join(p for p in (episode, _CANNOT_PLAY) if p)
    banner["dock_line"] = " · ".join(p for p in (episode, unplayed_words("away", "tv")) if p)


def episode_away(
    conn: sqlite3.Connection, show: lib.LibraryShow, season: int | None, number: int | None
) -> bool:
    return lost.cannot_play(conn, "tv", held_show_tmdb_id(conn, show), season, number)


def watched_with(conn: sqlite3.Connection, username: str) -> dict[str, dict[str, Any]]:
    """Whom *username* watches each title with, as Continue watching says it, by the title's key:
    their names, the words for a line, and the first one's picture."""
    shared = together.shared_titles(conn, username)
    if not shared:
        return {}
    pictures = avatar_urls(conn, {user_id for people in shared.values() for user_id, _ in people})
    said: dict[str, dict[str, Any]] = {}
    for key, people in shared.items():
        names = [name for _, name in people]
        said[key] = {
            "names": names,
            "long": with_words(names)[1],
            "avatar": pictures[people[0][0]],
        }
    return said


def with_words(names: Sequence[str]) -> tuple[str, str]:
    """Whom a title is watched with, in the few words a poster holds and in those of a line."""
    more = len(names) - 1
    if not more:
        return f"With {names[0]}", f"With {names[0]}"
    rest = names[1] if more == 1 else f"{more} others"
    return f"With {names[0]} +{more}", f"With {names[0]} and {rest}"


def _episode_line(season: int | None, episode: int | None, title: str) -> str:
    line = f"Episode {episode or 0}" if season is None else f"Season {season} · Episode {episode}"
    return f'{line} · "{title}"' if title else line


def _episodes_href(show: lib.LibraryShow, season: int | None) -> str:
    return title_path(f"show-{show.key}", show.title, season=season)


def _banner(
    title: lib.LibraryMovie | lib.LibraryShow, line: str, pct: int | None, href: str, kind: str
) -> dict[str, Any]:
    """The banner for a library title; its ref opens the title's detail overlay."""
    return {
        "kicker": "Continue watching",
        "title": title.title,
        "ref": f"{kind}-{title.key}",
        "href": title_path(f"{kind}-{title.key}", title.title, year=title.year),
        "line": line,
        "progress_pct": pct,
        "primary": {"label": "Resume", "href": href},
        "episodes_href": None,
        **_banner_art(title.key),
    }


def _mark_banner(banner: dict[str, Any], of: dict[str, Any]) -> None:
    """Give the banner the marks of the card it stands for."""
    copied = ("watched", "mark_kind", "mark_key", "dismiss_ref", "together")
    banner.update({k: of[k] for k in copied})


def _ago(when: datetime, now: datetime) -> str:
    days = (now.date() - when.date()).days
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"


def _why(
    lead: dict[str, Any], kind: str, words: str, since: tuple[datetime, datetime] | None = None
) -> dict[str, Any]:
    """*lead*, with the pill that says why it leads: *kind* colours it. With *since*, when and
    now, the words end in how long ago that was, which the page says again by the viewer's day."""
    if since:
        lead["when"] = {"at": since[0].isoformat(), "ago": _ago(*since)}
        words = f"{words} {lead['when']['ago']}"
    lead["why"] = {"kind": kind, "words": words}
    return lead


def _library_lead(
    title: lib.LibraryMovie | lib.LibraryShow, of: dict[str, Any], line: str | None = None
) -> dict[str, Any]:
    """The lead for a library title whose card is *of*: a film plays, a show opens its page."""
    kind, key = _kind_of(title), title.key
    lead = {
        "title": of["title"],
        "ref": f"{kind}-{key}",
        "href": title_path(f"{kind}-{key}", title.title, year=title.year),
        "line": line or of["subtitle"],
        "progress_pct": None,
        "primary": {
            "label": "Play",
            "href": play_href(key, origin="/") if kind == "movie" else of["href"],
        },
        "episodes_href": None,
        "dock_line": of["subtitle"],
        **_banner_art(key),
    }
    _mark_banner(lead, of)
    return lead


def _arrived(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
    skip: set[str],
) -> list[tuple[datetime, lib.LibraryMovie | lib.LibraryShow, asked_repo.Request]]:
    """What this person asked for that is now in the library, unwatched and not in *skip*, with
    when it came and the newest request there for it, which the title's card goes by, newest
    first. One the library held before they asked is left out: when it came for them is not known."""
    requests = asked_repo.requests_of(conn, username)
    if not requests:
        return []
    held = asked_repo.held_library(conn, username, libraries, index)
    found: dict[str, tuple[datetime, lib.LibraryMovie | lib.LibraryShow, asked_repo.Request]] = {}
    newest: dict[str, asked_repo.Request] = {}
    for request in requests:
        ref = held.ref_of(request)
        if ref is None or ref in skip or not held.is_there(ref, request.season):
            continue
        if held.is_watched(ref, request.season):
            continue
        newest.setdefault(ref, request)
        kind, _, key = ref.partition("-")
        title = held.movies.get(key) if kind == "movie" else held.shows.get(key)
        if title is None:
            continue
        landed = _added(title.added_at)
        if landed >= request.asked_at and (ref not in found or found[ref][0] < landed):
            found[ref] = (landed, title, newest[ref])
    return sorted(found.values(), key=lambda came: came[0], reverse=True)


def _asked_words(
    request: asked_repo.Request, landed: datetime, now: datetime
) -> tuple[str, tuple[datetime, datetime] | None]:
    """What the lead says of what *request* asked for, as ``_why`` takes it: when it came, or
    how much of it is here where that is only some of what is out."""
    view = catalog.download_view()
    if request.kind == "tv" and request.tmdb_id and isinstance(view, catalog.EngineView):
        state = view.title_state("tv", request.tmdb_id)
        seasons = [
            s
            for s in (state.seasons if state else ())
            if (s.number and s.wanted if request.season is None else s.number == request.season)
        ]
        here, out = sum(s.with_file for s in seasons), sum(s.aired for s in seasons)
        if 0 < here < out:
            is_are = "is" if here == 1 else "are"
            return f"You asked for this · {here} of {out} episodes {is_are} here", None
    return "You asked for this · arrived", (landed, now)


def _top_pick(
    conn: sqlite3.Connection, username: str, index: catalog.LibraryIndex
) -> tuple[sqlite3.Row, str | None] | None:
    """The person's own pick shown first on this visit, and its library ref if the library has it."""
    shown = visits.read_visit(conn, username).spotlight or ""
    media_type, _, tmdb = shown.partition(":")
    if media_type not in ("movie", "tv") or not tmdb.isdigit():
        return None
    row = conn.execute(
        "SELECT id, title, year, media_type, tmdb_id, reason, backdrop_url FROM user_picks"
        " WHERE username = ? AND media_type = ? AND tmdb_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (username, media_type, int(tmdb)),
    ).fetchone()
    if row is None:
        return None
    held = index.movies_by_tmdb if media_type == "movie" else index.shows_by_tmdb
    return row, held.get(int(tmdb))


def _pick_lead(row: sqlite3.Row) -> dict[str, Any]:
    """The lead for a pick the library does not have: More info opens it, where it is had."""
    kind = "movie" if row["media_type"] == "movie" else "show"
    ref = f"pick-{row['id']}"
    href = title_path(ref, row["title"], year=row["year"], kind=kind)
    return {
        "title": row["title"],
        "ref": ref,
        "kind": kind,
        "href": href,
        "line": row["reason"] or "",
        "progress_pct": None,
        "primary": {"label": "More info", "href": href, "opens": True},
        "episodes_href": None,
        "backdrop_url": catalog.tmdb_image_url(row["backdrop_url"], "w1280"),
        "poster_url": None,
    }


def _trending_held(index: catalog.LibraryIndex) -> list[str]:
    """The library refs of this week's trending titles, as last fetched; TMDB is not asked."""
    shelves = catalog.held_shelves()
    # A shelf TMDB never answered is missing, so the first is trending only with all there.
    if len(shelves) != len(catalog.SHELVES) or catalog.SHELVES[0][0] != "trending":
        return []
    refs = []
    for item in shelves[0]:
        tmdb = item.get("id")
        held = index.movies_by_tmdb if item.get("media_type") == "movie" else index.shows_by_tmdb
        ref = held.get(tmdb) if isinstance(tmdb, int) else None
        if ref:
            refs.append(ref)
    return refs


def _row(row_id: str, title: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """A row; *row_id* names it in ?all=."""
    return {
        "id": row_id,
        "title": title,
        "items": items,
        "total": len(items),
        "library": False,
        "kind": None,
        "page_size": None,
        "next": None,
    }


def _kind_of(title: lib.LibraryMovie | lib.LibraryShow) -> str:
    return "movie" if isinstance(title, lib.LibraryMovie) else "show"


def recently_added(
    titles: Sequence[lib.LibraryMovie | lib.LibraryShow], now: datetime
) -> list[lib.LibraryMovie | lib.LibraryShow]:
    """The Recently added row: those of *titles* added of late, newest first."""
    cutoff = now - timedelta(days=RECENT_DAYS)
    return lib.newest_first([t for t in titles if _added(t.added_at) >= cutoff])


def _paged_row(
    title: str,
    kind: str,
    entries: Sequence[lib.LibraryMovie | lib.LibraryShow],
    items: list[dict[str, Any]],
    *,
    library: bool = True,
) -> dict[str, Any]:
    """A row of titles of the library, newest first, and where its first page ends."""
    more = len(entries) > ROW_PAGE_SIZE
    return {
        **_row(kind, title, items),
        "total": len(entries),
        "library": library,
        "kind": kind,
        "page_size": ROW_PAGE_SIZE,
        "next": lib.cursor_text(lib.row_cursor(entries[ROW_PAGE_SIZE - 1])) if more else None,
    }


def _row_grid(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    row: dict[str, Any],
    entries: Sequence[lib.LibraryMovie | lib.LibraryShow] | None,
    sort: str | None,
    cards_of: Callable[[Sequence[lib.LibraryMovie | lib.LibraryShow]], list[dict[str, Any]]],
) -> dict[str, Any]:
    """The row *row* opened as a grid, in the order *sort* asks for if it has that one: its first
    cards, and for one that pages (with *entries*, whose cards *cards_of* makes) where they end."""
    items: list[dict[str, Any]] = row["items"]
    order: lib.RowOrder = "az" if sort == "az" else "added"
    end = None
    total = len(items)
    if entries is not None:
        page, end = library_page(conn, username, libraries, entries, order, GRID_PAGE_SIZE)
        items = cards_of(page)
        total = len(entries)
    elif order == "az":
        items = sorted(items, key=lambda c: (lib.sort_title(c["title"]), c["title"].casefold()))
    return {
        "id": row["id"],
        "title": row["title"],
        "items": items,
        "sort": order,
        "total": total,
        "next": end,
        "loads_later": False,
    }


def _any_scored(conn: sqlite3.Connection, cards: Sequence[Mapping[str, Any]]) -> bool:
    """Whether one of the asked row's *cards* will come with a line of scores."""
    refs = [
        {"tmdb_ref": tmdb_ref(title_key("movie" if c["kind"] == "movie" else "tv", c["tmdb_id"]))}
        for c in cards
    ]
    return any(len(r) > 1 for r in scored(conn, refs))


@router.api_route("/watch", methods=["GET", "HEAD"])
def old_watch_address(request: Request) -> Response:
    """Watch's address before it moved to the root; the browser keeps the hash itself."""
    query = request.url.query
    return RedirectResponse("/" + (f"?{query}" if query else ""), status_code=301)


@router.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def watch_page(
    request: Request,
    view: str = "rows",
    q: str = "",
    row_id: Annotated[str, Query(alias="all")] = "",
) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if view == "list":
        to = list_page.address_of(request.query_params, admin=_is_admin(request, conn, username))
        return RedirectResponse(to, status_code=302)
    return watch_shell(request, username, conn, q=q, row_id=row_id)


def watch_shell(
    request: Request,
    username: str,
    conn: sqlite3.Connection,
    *,
    q: str = "",
    row_id: str = "",
    asked: Mapping[str, str] | None = None,
    dl_open: bool = False,
) -> Response:
    """The Watch page, which each of its own addresses serves; *asked* stands in for the
    address's query, and *dl_open* opens Downloading as ``?dl=1`` does."""
    # Imported where used: home_rows builds on this module.
    from mediaman.web.routes.watch import home_rows

    is_admin = _is_admin(request, conn, username)
    q = q.strip()[:_QUERY_MAX]
    tmdb = TmdbClient.from_db(conn, request.app.state.config.secret_key)
    tmdb_configured = tmdb is not None
    libraries = lib.scanned_library_ids(conn)
    now = now_utc()
    set_up = plex_is_configured(conn)
    plex = _OptionalPlex(request, conn, None if set_up else "not_set_up", fresh=_reloading(request))

    movies = lib.newest_first(lib.library_movies(conn, libraries))
    shows = lib.newest_first(lib.library_shows(conn, libraries))
    marks = seen_titles.person_marks(conn, username)
    covered = seen_titles.seen_films(conn, username, libraries)
    seen_shows = lib.show_seen(conn, username, libraries)
    cards: dict[tuple[str, str], dict[str, Any]] = {}

    def cards_of(titles: Sequence[lib.LibraryMovie | lib.LibraryShow]) -> list[dict[str, Any]]:
        """The cards of *titles*, each built and scored once however many rows hold it."""
        new = list(
            {(_kind_of(t), t.key): t for t in titles if (_kind_of(t), t.key) not in cards}.values()
        )
        new_movies = [t for t in new if isinstance(t, lib.LibraryMovie)]
        built = zip(
            new_movies,
            movie_cards(conn, username, new_movies, marks, covered),
            strict=True,
        )
        cards.update({("movie", m.key): c for m, c in built})
        cards.update(
            {
                ("show", t.key): show_card(t, seen_shows.get(t.key), _title_fields(marks, t))
                for t in new
                if isinstance(t, lib.LibraryShow)
            }
        )
        scored(conn, [cards[_kind_of(t), t.key] for t in new])
        return [cards[_kind_of(t), t.key] for t in titles]

    films = {m.key: m for m in movies}
    by_key = {s.key: s for s in shows}
    try:
        continue_row, _first = _continue_watching(
            conn, username, plex, films, by_key, marks, up_next=now
        )
    except BaseException:
        plex.end_reads()
        raise
    # A page that gets this far does not wait for a read it did not use.
    plex.drop_reads()
    plex.check_reachable()
    scored(conn, continue_row)

    titles: list[lib.LibraryMovie | lib.LibraryShow] = [*movies, *shows]
    newest = lib.newest_first(titles)
    recent = recently_added(newest, now)
    tv = [s for s in shows if not s.anime]
    anime = [s for s in shows if s.anime]
    index = catalog.library_index(conn, tmdb, libraries, lib.library_movies, lib.library_shows)
    continuing = {c["dismiss_ref"] for c in continue_row}
    up_next = home_rows.with_copies(home_rows.up_next(continuing, recent), index)
    just_added = not continuing
    arrived_above = up_next if just_added else frozenset()
    wished = home_rows.asked_cards(conn, username, libraries, index, up_next, arrived_above)
    above = home_rows.with_copies(up_next | home_rows.refs_of(wished), index)
    asked_scored = _any_scored(conn, wished)
    fresh = [t for t in recent if home_rows.ref_of(t) not in above]
    # Only a row's first page is drawn; the rest of it is read when its grid or next page is.
    cards_of(fresh[:ROW_PAGE_SIZE] + newest[:1])
    picks_on = get_bool_setting(conn, "suggestions_enabled", default=True)

    def library_title(ref: str) -> lib.LibraryMovie | lib.LibraryShow | None:
        kind, _, key = ref.partition("-")
        return films.get(key) if kind == "movie" else by_key.get(key)

    def lead_of_ref(
        ref: str,
        why: str,
        words: str,
        line: str | None = None,
        since: tuple[datetime, datetime] | None = None,
    ) -> dict[str, Any]:
        title = library_title(ref)
        assert title is not None
        of = cards_of([title])[0]
        lead = _library_lead(title, of, line)
        if isinstance(title, lib.LibraryMovie):
            away = lost.cannot_play(conn, "movie", title.tmdb_id)
        else:
            away = lost.cannot_play(conn, "tv", held_show_tmdb_id(conn, title))
        if away:
            _cannot_play({}, lead, lead["href"])
        return _why(lead, why, words, since)

    arrived = _arrived(conn, username, libraries, index, continuing) if set_up else []
    # Each Up next card's lead and when it was played, taken off the card the row sends.
    leads = [(c.pop("lead"), _added(c.pop("played_at"))) for c in continue_row]
    for lead, played in leads:
        said = "you watched it" if now - played <= _LEAD_JUST else "last watched"
        _why(lead, "resume", f"Continue watching · {said}", (played, now))
    played_today = [lead for lead, played in leads if now - played <= _LEAD_JUST]
    banner: dict[str, Any] | None = None
    for landed, title, ask in arrived[:1]:
        if now - landed <= _LEAD_JUST:
            words, since = _asked_words(ask, landed, now)
            banner = lead_of_ref(f"{_kind_of(title)}-{title.key}", "arrived", words, since=since)
    if banner is None and played_today:
        banner = played_today[0]
    if banner is None and arrived and now - arrived[0][0] <= _LEAD_RECENT:
        landed, title, ask = arrived[0]
        words, since = _asked_words(ask, landed, now)
        banner = lead_of_ref(f"{_kind_of(title)}-{title.key}", "arrived", words, since=since)
    if banner is None and continue_row:
        banner = leads[0][0]
    pick = _top_pick(conn, username, index) if banner is None and picks_on else None
    # The lead's title as Watch next is told of it, where its ref does not name one.
    unheld_pick = None
    if pick is not None:
        row, ref = pick
        lead = (
            lead_of_ref(ref, "pick", "Picked for you", row["reason"])
            if ref and library_title(ref)
            else _pick_lead(row)
        )
        if lead["ref"].startswith("pick-"):
            unheld_pick = f"tmdb-{row['media_type']}-{row['tmdb_id']}"
        banner = _why(lead, "pick", "Picked for you")
    if banner is None:
        trending = [r for r in _trending_held(index) if library_title(r)]
        if trending:
            banner = lead_of_ref(trending[0], "trending", "Trending this week · ready to play")
    if banner is None and newest:
        first = newest[0]
        added = _added(first.added_at)
        # Only as true as the New in the library row: an older newest title gets a neutral label.
        words = "New in the library · added" if recent else "From your library"
        since = (added, now) if recent else None
        banner = lead_of_ref(f"{_kind_of(first)}-{first.key}", "recent", words, since=since)

    # Up next stands at the lead's foot; with nothing in progress, what came in of late does.
    dock: list[dict[str, Any]] = [lead for lead, _played in leads]
    dock_title = "Up next"
    if not dock and recent:
        dock_title = "Just added"
        dock = [
            lead_of_ref(
                f"{_kind_of(t)}-{t.key}",
                "recent",
                "New in the library · added",
                since=(_added(t.added_at), now),
            )
            for t in recent[: home_rows.DOCK_ADDED]
        ]

    # Discover goes between the rows above the "Your library" divider and those under it.
    entries: dict[str, Sequence[lib.LibraryMovie | lib.LibraryShow]] = {
        "recent": recent,
        "movies": movies,
        "tv": tv,
        "anime": anime,
    }
    new = _paged_row(
        "New in the library",
        "recent",
        fresh,
        cards_of(fresh[:ROW_PAGE_SIZE]),
        library=False,
    )
    # See all holds everything new, what the row leaves out too.
    new["total"] = len(recent)
    # The library's own rows are links on the home: a row opens as a grid alone.
    rows = [_row("continue", "Up next", continue_row), new]
    doors = [
        {
            "id": door_id,
            "name": name,
            "count": len(entries[door_id]),
            "unit": unit if len(entries[door_id]) == 1 else f"{unit}s",
        }
        for door_id, name, unit in (
            ("movies", "Movies", "film"),
            ("tv", "TV", "show"),
            ("anime", "Anime", "show"),
        )
        if entries[door_id]
    ]
    asked_waiting = has_any(conn, username, libraries, index, up_next, just_added)
    later = [_ASKED_ROW, *([_RECOMMENDED_ROW] if picks_on else [])] + (
        [catalog.SHELVES[0][:2]] if tmdb_configured else []
    )
    # What ?all= may name. Not set up, the page has no row of its own to open, but an admin still
    # has what the scans found.
    grid_titles = {r["id"]: r["title"] for r in rows if set_up} | dict(later)
    if set_up:
        grid_titles |= {"movies": "Movies", "tv": "TV", "anime": "Anime"}
    if set_up or is_admin:
        grid_titles["library"] = _LIBRARY_TITLE
    grid: dict[str, Any] | None = None
    if asked is None:
        asked = request.query_params
    if not (q or asked.get("genre") or asked.get("person")):
        if row_id in dict(later):
            grid = {"id": row_id, "title": grid_titles[row_id], "items": [], "total": None}
            grid |= {"sort": None, "next": None, "loads_later": True}
        elif "library" in grid_titles and row_id in _LIBRARY_GRIDS:
            # The grid of a row of the library is All titles with that filter.
            type_ = all_titles.known_type(
                asked.get("type") if row_id == "library" else row_id, is_admin
            )
            sort = all_titles.known_sort(asked.get("sort"), is_admin)
            by_ref: dict[str, lib.LibraryMovie | lib.LibraryShow] = {
                **{f"movie-{m.key}": m for m in movies},
                **{f"show-{s.key}": s for s in shows},
            }
            grid = {"id": "library", "title": _LIBRARY_TITLE, "sort": sort, "loads_later": False}
            grid |= all_titles.in_one_read(
                conn,
                lambda: all_titles.page_of(
                    conn,
                    username,
                    libraries,
                    all_titles.load(
                        conn,
                        username,
                        libraries,
                        movies,
                        shows,
                        admin=is_admin,
                        seen=all_titles.seen_of(seen_movies(conn, username) | covered, seen_shows),
                        view=catalog.download_view() if type_ == "evicted" else None,
                    ),
                    lambda refs: dict(zip(refs, cards_of([by_ref[r] for r in refs]), strict=True)),
                    type_=type_,
                    sort=sort,
                    limit=GRID_PAGE_SIZE,
                    now=now,
                ),
            )
        elif row_id in grid_titles:
            opened = next(r for r in rows if r["id"] == row_id)
            grid = _row_grid(
                conn, username, libraries, opened, entries.get(row_id), asked.get("sort"), cards_of
            )
    # Downloading asked for by its address is listed in the page too, for a browser without
    # JavaScript, from the last answer only: a service that hangs must not hold the page.
    dl_open = dl_open or asked.get("dl") == "1"
    answer = strip.shared.newest()
    downloading_as_of = _as_of(answer.age_s) if answer and answer.age_s > strip.STALE_S else ""
    downloading = (
        payload_for(conn, request.app.state.config.secret_key, username, answer) if answer else None
    )
    # The search words its rows from these as the page comes, not only once the strip has answered.
    if downloading:
        listed_rows = downloads_titles.last_listed(
            conn, username, list_keys_of(downloading), admin=is_admin
        )
        if listed_rows is not None:
            add_listed(downloading, listed_rows)
    # An old answer is said by its age in the list; nothing failed unless the answer says so.
    listed = downloading
    if answer is not None and downloading and downloading_as_of and not answer.strip.outage:
        listed = downloading | {"outage": ""}
    # The scripted row starts only from a fresh answer: an old one is old because nobody asked
    # lately, and would open the row on titles long gone, then shut it at the first poll.
    seeded = None if downloading_as_of else downloading
    library_total = sum(count_titles(conn).values()) if is_admin else len(titles)
    downloads_on = can_download()
    return _render(
        request,
        "watch.html",
        {
            "username": username,
            "banner": banner,
            "dock": dock,
            "dock_title": dock_title,
            "doors": doors,
            "rows": [row for row in rows if row["items"]],
            # Not set up blanks the browse rows (nothing can play); a failure part way only
            # drops what came from Plex and shows a notice above the rows.
            "watch_error": None if set_up else "not_set_up",
            "plex_unreachable": set_up and plex.error is not None,
            "is_admin": is_admin,
            "q": q,
            "tmdb_configured": tmdb_configured,
            "libraries_picked": bool(libraries),
            "picks_on": picks_on,
            "asked_waiting": set_up and asked_waiting,
            "asked_scored": asked_scored,
            "dl_open": dl_open,
            "downloads_on": downloads_on["movie"] or downloads_on["show"],
            "downloads_off": not (downloads_on["movie"] or downloads_on["show"]),
            "downloads_unset": is_admin and _downloads_unset(conn),
            "downloading": listed,
            "downloading_as_of": downloading_as_of,
            "grid": grid,
            "library_types": [t for t in all_titles.TYPES if is_admin or not t[2]],
            "library_total": library_total,
            "page_data": {
                "is_admin": is_admin,
                "tmdb_configured": tmdb_configured,
                "can_download": downloads_on,
                "q": q,
                "grids": grid_titles,
                "library_total": library_total,
                "up_next": sorted(up_next),
                "just_added": just_added,
                "lead": unheld_pick or (banner["ref"] if banner else None),
                "grid": {k: grid.get(k) for k in ("id", "total", "next", "counts", "fact", "empty")}
                if grid
                else None,
                "settings_tmdb_href": "/settings/connections/tmdb" if is_admin else None,
                "downloading": seeded,
                "taste": _search_taste(conn, username, now),
                "taste_invite": _taste_invite(conn, username, request.app.state.config.secret_key),
            },
        },
    )


# A title's last segment: any name, then the number that decides which title it is.
_TITLE_SEGMENT_RE = re.compile(r"(?:.*-)?(?:tmdb|rec|pick)?[0-9]{1,18}")
_SEASON_SEGMENT_RE = re.compile(r"season-[0-9]{1,4}")
_PROFILE_SECTIONS = frozenset(
    {
        "picture",
        "email",
        "password",
        "plex",
        "devices",
        "notifications",
        "audio",
        "subtitles",
        "taste",
        "security",
        "claude",
    }
)
_PROFILE_SUBS = frozenset(
    {("subtitles", "language"), ("security", "two-step"), ("security", "codes")}
)
# The panes of Settings, with the older addresses of sections that moved: the page is served and
# its script steps on to where the section's settings are now.
_SETTINGS_SECTIONS = frozenset(
    {
        "overview",
        "libraries",
        "cleanup",
        "email",
        "ai",
        "tvs",
        "users",
        "connections",
        "setup",
        "general",
        "integrations",
        "newsletter",
    }
)
# The engine's panes of Settings, there only while the engine is awake. "indexers", "clients" and
# "engine" are older addresses of "downloading", "files", "profiles" and "media" of "libraries".
_ENGINE_SETTINGS_SECTIONS = frozenset(
    {"downloading", "indexers", "clients", "engine", "files", "profiles", "media"}
)
# The views below Libraries that have a path and no number or name of their own.
# "new", "doubts" and "turned" are gone: the script steps up to Libraries.
_LIBRARIES_SUBS = frozenset({"new", "doubts", "turned", "choose", "paths", "not-taken"})
# A library or a title among them, by its number or a draft's name, also below "not-taken".
_LIBRARY_VIEW_RE = re.compile(
    r"(not-taken/)?(library-[A-Za-z0-9_-]{1,64}|title-(movie|tv)-[0-9]{1,18})"
)
_DOWNLOADING_SUBS = frozenset(
    {"nzbget", "order", "indexer-new", "library-movie", "library-tv", "library-anime"}
)
_INDEXER_RE = re.compile(r"indexer-[0-9]{1,18}")
# The other copies of a title, by the key its row in Downloads has.
_COPIES_RE = re.compile(r"(movie|tv)-[1-9][0-9]{0,9}(:better)?")
#: The rows of Finish setting up that have an address of their own.
_OVERVIEW_ROWS = frozenset(
    {"plex", "tmdb", "library", "nzbget", "indexer", "email", "address", "delete"}
)
_SETTINGS_CARDS = frozenset(
    {
        "plex",
        "email",
        "ai",
        "tmdb",
        "omdb",
        "openai",
        "anthropic",
        # No card any more: the page opens Connections for an old link.
        "docker",
    }
)
_CONNECTIONS_CARDS = frozenset({"plex", "tmdb", "omdb"})
_STORAGE_TABS = frozenset({"reclaimable", "evicted", "films", "tv", "anime", "other"})
_DISK_ADD_STEPS = frozenset({"what", "ready"})
_DISK_ID_RE = re.compile(r"[0-9]{1,18}")
_STORAGE_TABS_MOVED = {
    "scheduled": "/storage/reclaimable",
    "deleted": "/storage/evicted",
    "activity": "/history",
}
_GENRE_RE = re.compile(r"[A-Za-z0-9-]{1,40}")
_PERSON_RE = re.compile(r"[0-9]{1,18}(?:-.*)?")
_ROW_RE = re.compile(r"[a-z_]{1,40}")


def _shell_at(request: Request, valid: bool, *, row_id: str = "") -> Response:
    """The Watch page at one of its own addresses, or 404 for a path it has no screen at."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not valid:
        raise HTTPException(status_code=404)
    username, conn = resolved
    return watch_shell(request, username, conn, row_id=row_id)


@router.api_route("/show/{name}", methods=["GET", "HEAD"], response_class=HTMLResponse)
@router.api_route("/movie/{name}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def title_at(request: Request, name: str) -> Response:
    return _shell_at(request, _TITLE_SEGMENT_RE.fullmatch(name) is not None)


@router.api_route("/show/{name}/{season}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def season_at(request: Request, name: str, season: str) -> Response:
    valid = _TITLE_SEGMENT_RE.fullmatch(name) and _SEASON_SEGMENT_RE.fullmatch(season)
    return _shell_at(request, bool(valid))


@router.api_route("/profile", methods=["GET", "HEAD"], response_class=HTMLResponse)
@router.api_route("/storage", methods=["GET", "HEAD"], response_class=HTMLResponse)
@router.api_route("/storage/add", methods=["GET", "HEAD"], response_class=HTMLResponse)
@router.api_route("/tvs", methods=["GET", "HEAD"], response_class=HTMLResponse)
@router.api_route("/tvs/pair", methods=["GET", "HEAD"], response_class=HTMLResponse)
def pane_at(request: Request) -> Response:
    return _shell_at(request, True)


@router.api_route("/profile/{section}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def profile_section_at(request: Request, section: str) -> Response:
    return _shell_at(request, section in _PROFILE_SECTIONS)


@router.api_route("/profile/{section}/{sub}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def profile_sub_at(request: Request, section: str, sub: str) -> Response:
    return _shell_at(request, (section, sub) in _PROFILE_SUBS)


@router.api_route("/storage/{tab}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def storage_tab_at(request: Request, tab: str) -> Response:
    if tab in _STORAGE_TABS_MOVED:
        # Links people kept still land on what the tab became.
        return RedirectResponse(_STORAGE_TABS_MOVED[tab], status_code=301)
    return _shell_at(request, tab in _STORAGE_TABS)


@router.api_route("/storage/add/{step}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def disk_add_at(request: Request, step: str) -> Response:
    return _shell_at(request, step in _DISK_ADD_STEPS)


@router.api_route("/storage/disk/{disk_id}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def disk_at(request: Request, disk_id: str) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if not (_DISK_ID_RE.fullmatch(disk_id) and _disk_known(conn, int(disk_id))):
        raise HTTPException(status_code=404)
    return watch_shell(request, username, conn)


def _disk_known(conn: sqlite3.Connection, disk_id: int) -> bool:
    return (
        conn.execute("SELECT 1 FROM engine_disks WHERE id = ?", (disk_id,)).fetchone() is not None
    )


@router.api_route("/genre/{slug}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def genre_at(request: Request, slug: str) -> Response:
    return _shell_at(request, _GENRE_RE.fullmatch(slug) is not None)


@router.api_route("/person/{ref}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def person_at(request: Request, ref: str) -> Response:
    return _shell_at(request, _PERSON_RE.fullmatch(ref) is not None)


@router.api_route("/all/{row}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def row_at(request: Request, row: str) -> Response:
    valid = _ROW_RE.fullmatch(row) is not None
    return _shell_at(request, valid, row_id=row if valid else "")


def _downloads_unset(conn: sqlite3.Connection) -> bool:
    """Whether downloading is on and still has to be set up."""
    if engine_mode() == "off":
        return False
    # Imported where used: with downloads off no engine code is loaded.
    from mediaman.domain.engine.search.runner import searches_wait

    return searches_wait(conn)


def engine_settings_shown() -> bool:
    """Whether Settings has the engine's sections: only while the engine is on."""
    return engine_mode() != "off"


def _downloading_sub_valid(sub: str) -> bool:
    return sub in _DOWNLOADING_SUBS or _INDEXER_RE.fullmatch(sub) is not None


def _libraries_sub_valid(sub: str) -> bool:
    return sub in _LIBRARIES_SUBS or _LIBRARY_VIEW_RE.fullmatch(sub) is not None


def downloads_sub_valid(sub: str) -> bool:
    """Whether /downloads/<sub> is a page of Downloads: there only while the engine is on."""
    return engine_settings_shown() and _downloading_sub_valid(sub)


def copies_key_valid(key: str) -> bool:
    """Whether /downloads/copies/<key> is an address: there only while the engine is on."""
    return engine_settings_shown() and _COPIES_RE.fullmatch(key) is not None


def settings_section_valid(section: str, sub: str | None = None) -> bool:
    """Whether /settings/<section>[/<sub>] is an address of Settings; *sub* may hold a slash."""
    if section in _ENGINE_SETTINGS_SECTIONS:
        subs = {"downloading": _downloading_sub_valid, "files": _libraries_sub_valid}
        if sub is not None and not (section in subs and subs[section](sub)):
            return False
        return engine_settings_shown()
    if section not in _SETTINGS_SECTIONS:
        return False
    if sub is None:
        return True
    if section == "libraries":
        return _libraries_sub_valid(sub) and engine_settings_shown()
    if section == "users":
        return _KEY_RE.fullmatch(sub) is not None
    views = {
        "integrations": _SETTINGS_CARDS,
        "connections": _CONNECTIONS_CARDS,
        "overview": _OVERVIEW_ROWS,
        "setup": _OVERVIEW_ROWS,
        "email": {"letter"},
    }
    return sub in views.get(section, ())


def _as_of(age_s: float) -> str:
    """How old an answer is, for a list that may be a while behind."""
    minutes = int(age_s // 60)
    if minutes < 1:
        return f"As of {int(age_s)} s ago"
    if minutes < 60:
        return f"As of {minutes} min ago"
    if minutes < 48 * 60:
        return f"As of {minutes // 60} h ago"
    return f"As of {minutes // 1440} days ago"


def _search_taste(conn: sqlite3.Connection, username: str, now: datetime) -> dict[str, Any] | None:
    """The search sheet's picks for this person alone; none where they asked that their history
    is not used."""
    user_id = assist_repo.user_id_of(conn, username)
    if user_id is None or not assist_repo.uses_history(conn, user_id):
        return None
    return search_taste(conn, username, user_id, now)


def _taste_invite(
    conn: sqlite3.Connection, username: str, secret_key: str
) -> dict[str, Any] | None:
    """Whether Recommended's place asks the person to check in (``state`` "unknown"), says their
    taste moved ("moved"), or neither; None when nothing is to be said."""
    # Read here: the taste routes reach this module through search.
    from mediaman.web.routes import taste as taste_routes

    user_id = assist_repo.user_id_of(conn, username)
    return None if user_id is None else taste_routes.taste_invite(conn, user_id, secret_key)


def beside[T](read: Callable[[], T]) -> Callable[[], T]:
    """Begin *read*, one read of Plex, on a thread of its own. What comes back gives its answer,
    and reads it there and then where every thread was taken."""
    begun = _EPISODE_READS.submit(read)
    return cache(lambda: read() if begun.cancel() else begun.result())


def _last_played(progress: Mapping[str, WatchProgress]) -> WatchProgress | None:
    played = (p for p in progress.values() if p.played)
    return max(played, key=lambda p: p.updated_at, default=None)


def _primary_episode(
    plex: PlexWatch,
    show: PlexShow,
    progress: dict[str, WatchProgress],
    episodes_of: Callable[[str], list[PlexEpisode]],
    origin: str,
    counted: lib.ShowSeen | None = None,
    *,
    item_of: Callable[[str], PlexItem] | None = None,
    gone: Collection[int] = (),
) -> tuple[dict[str, str] | None, int | None]:
    """The show page's main button, and the season of the episode it plays; no button when no
    episode can be played. *counted* saves reading the seasons it says are seen when looking
    back from the start. *item_of* gives the episode last played, else *plex* is asked. *gone*
    are the seasons removed, which *show* no longer lists."""
    last = _last_played(progress)
    found: tuple[PlexSeason, PlexEpisode] | None = None
    if last is not None:
        try:
            item = (item_of or plex.get_item)(last.rating_key)
            if item.parent_index not in gone and (resumable(last) or not last.seen):
                label = episode_label(item.parent_index, item.index)
                if resumable(last):
                    href = play_href(last.rating_key, resume=True, origin=origin)
                    return {"label": f"Resume {label}", "href": href}, item.parent_index
                return {
                    "label": f"Play {label}",
                    "href": play_href(last.rating_key, origin=origin),
                }, (item.parent_index)
            if item.parent_index:
                found = _first_unseen(
                    show.seasons, episodes_of, progress, (item.parent_index, item.index or 0)
                )
        except PlexItemNotFound:
            pass  # the last-played episode is gone; start from the beginning
    if found is None:
        # With every episode seen it starts over at the first.
        unread = [s for s in show.seasons if not _counted_watched(counted, s)]
        found = _first_unseen(unread, episodes_of, progress) or _first_unseen(
            show.seasons, episodes_of, {}
        )
    if found is not None:
        season, episode = found
        return {
            "label": f"Play {episode_label(season.index, episode.index)}",
            "href": play_href(episode.rating_key, origin=origin),
        }, season.index
    return None, None


def removed_seasons(
    conn: sqlite3.Connection, key: str, tmdb_id: int | None, tvdb_id: int | None, title: str
) -> set[int]:
    """The seasons of the library show *key* that mediaman removed and has no files of."""

    def held() -> set[int]:
        view = catalog.download_view()
        known = tmdb_id or (view.tmdb_id_for_tvdb(tvdb_id) if tvdb_id else None)
        return view.seasons_with_files(known) if known else set()

    return seasons_gone(conn, show_ids(conn, tmdb_id, tvdb_id, None, title), key, held)


def without_seasons(show: PlexShow, gone: Collection[int]) -> PlexShow:
    """*show* as it will be once Plex has seen that the seasons *gone* are."""
    if not gone:
        return show
    seasons = [s for s in show.seasons if s.index not in gone]
    return replace(
        show,
        seasons=seasons,
        specials=None if 0 in gone else show.specials,
        last_episodes=show.last_episodes if seasons[-1:] == show.seasons[-1:] else None,
    )


def _episode_row(
    episode: PlexEpisode, progress: WatchProgress | None, origin: str
) -> dict[str, Any]:
    seen = progress is not None and progress.seen
    state = "in_progress" if resumable(progress) else "watched" if seen else "none"
    pct, left = progress_fields(progress) if state == "in_progress" and progress else (None, None)
    return {
        "number": episode.index,
        "title": episode.title,
        "minutes": _minutes(episode.duration_s),
        # A still drawn at most 176 px wide; none where Plex has none, which would only be a 404.
        "thumb_url": f"/api/watch/thumb/{episode.rating_key}?w=360" if episode.thumb else None,
        "key": episode.rating_key,
        "state": state,
        "watched": seen,
        "progress_pct": pct,
        "minutes_left": left,
        "href": play_href(episode.rating_key, resume=state == "in_progress", origin=origin),
    }


def _season_watched(
    episodes: list[PlexEpisode] | None,
    progress: Mapping[str, WatchProgress],
    counted: lib.ShowSeen | None,
    season: PlexSeason,
) -> bool:
    """Whether every episode of a season is seen, by its own list when the page read it, else
    by what is counted seen of it against both the last scan's and Plex's count of its episodes."""
    if episodes is not None:
        return bool(episodes) and all(is_seen(progress, e.rating_key) for e in episodes)
    return _counted_watched(counted, season)


def _counted_watched(counted: lib.ShowSeen | None, season: PlexSeason) -> bool:
    """Whether what is counted seen of *season* reaches both the last scan's and Plex's count of
    its episodes: an episode new since the scan is in Plex's alone, as is a season no scan has
    counted yet."""
    seen = counted.seasons.get(season.index) if counted else None
    if seen is None:
        return False
    total = max(seen.total or 0, season.episode_count or 0)
    return seen.marked or (total > 0 and seen.seen >= total)


@router.get("/watch/show/{show_key}")
def show_page(request: Request, show_key: str, season: int | None = None) -> Response:
    """A show's address of before: its page on Watch, on the season it names."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not is_valid_key(show_key):
        raise HTTPException(status_code=404)
    _username, conn = resolved
    show = lib.find_show(conn, lib.scanned_library_ids(conn), show_key)
    to = title_path(f"show-{show_key}", show.title if show else "", season=season)
    return RedirectResponse(to, status_code=301)


@router.get("/watch/movie/{key}")
def movie_page(request: Request, key: str) -> Response:
    """A film's address of before: its page on Watch."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    if not is_valid_key(key):
        raise HTTPException(status_code=404)
    _username, conn = resolved
    movie = lib.find_movie(conn, lib.scanned_library_ids(conn), key)
    if movie is None and (evicted := lib.evicted_film(conn, key)):
        return RedirectResponse(title_path(evicted[0], evicted[1]), status_code=301)
    title, year = (movie.title, movie.year) if movie else ("", None)
    return RedirectResponse(title_path(f"movie-{key}", title, year=year), status_code=301)


def _is_on_a_tv(conn: sqlite3.Connection, username: str, rating_key: str) -> bool:
    """Whether a TV plays the title for the person: a start anywhere else would end it there."""
    players = get_players()
    theirs = tvs.owned(conn, username)
    return any(held.token_hash and players.plays(held.token_hash, rating_key) for held in theirs)


def _following(
    conn: sqlite3.Connection, plex: PlexWatch, episode: PlexItem, origin: str | None
) -> tuple[dict[str, str] | None, str, str | NotKnown | None]:
    """The player's next episode, whether one follows (``next``, ``end`` or ``unknown``), and
    the words for one missing before it, or that this cannot be told just now."""
    try:
        following = plex.next_episode(episode.rating_key, episode)
    except PlexError:
        return None, "unknown", None
    show_key = episode.grandparent_rating_key or ""
    missing = missing_after(
        conn,
        show_key,
        episode.parent_index,
        episode.index,
        None if following is None else (following.season_index, following.index),
    )
    if following is None:
        return None, "end", missing
    show = lib.find_show(conn, lib.scanned_library_ids(conn), show_key)
    if show and episode_away(conn, show, following.season_index, following.index):
        return None, "unknown", None
    label = episode_label(following.season_index, following.index)
    shown = {
        "href": play_href(following.rating_key, origin=_origin_for(origin, following)),
        "label": f"{label} · {following.title}" if following.title else label,
        "show_key": show_key,
    }
    if isinstance(missing, str):
        shown["missing"] = missing
    return shown, "next", missing


def held_show_tmdb_id(conn: sqlite3.Connection, listed: lib.LibraryShow) -> int | None:
    """As ``_show_tmdb_id``, from what is held: TMDB is not asked."""
    return held_show_tmdb_ids(conn, [listed])[listed.key]


def held_show_tmdb_ids(
    conn: sqlite3.Connection, shows: Sequence[lib.LibraryShow]
) -> dict[str, int | None]:
    """``held_show_tmdb_id`` of each show, by its key, read at once."""
    rows = conn.execute(
        "SELECT show_rating_key, MAX(tmdb_id) AS tmdb_id FROM media_items"
        " WHERE show_rating_key IN (SELECT value FROM json_each(?)) GROUP BY show_rating_key",
        (json.dumps([show.key for show in shows]),),
    )
    own = {row["show_rating_key"]: row["tmdb_id"] for row in rows}
    return {
        show.key: own.get(show.key)
        or (catalog.held_tmdb_id_for_tvdb(show.tvdb_id) if show.tvdb_id else None)
        for show in shows
    }


def _kept_place(
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    film_tmdb_id: int | None,
    show: lib.LibraryShow | None,
) -> float | None:
    """Where *username* left a title that is back from an eviction, before the scan gives its
    progress back: the place the title page offers to resume at."""
    if item.type == "movie":
        return kept_place_by_tmdb_id(conn, username, film_tmdb_id) if film_tmdb_id else None
    if show is None or item.parent_index is None:
        return None
    was = kept_show_places(conn, username, show.tvdb_id, held_show_tmdb_id(conn, show))
    place = was.get((item.parent_index, item.index or 0))
    return place.position_s if place is not None and resumable(place) else None


def start_place(
    conn: sqlite3.Connection,
    username: str,
    item: PlexItem,
    film_tmdb_id: int | None,
    show: lib.LibraryShow | None,
    progress: WatchProgress | None,
    resume: bool,
) -> float:
    """Where a play of *item* starts for *username*, whose *progress* of it this is; *resume*
    is for a place too near the start to be offered by itself."""
    if progress is None:
        return _kept_place(conn, username, item, film_tmdb_id, show) or 0
    # A reload or Back reopens the bare address and must not restart the video and overwrite
    # the place already saved.
    if not progress.watched and (resume or resumable(progress)):
        return progress.position_s
    return 0


@router.get("/watch/play/{rating_key}", response_class=HTMLResponse)
def play_page(
    request: Request,
    rating_key: str,
    resume: str = "",
    origin: str | None = Query(None, alias="from"),
    next_part: str = Query("", alias="next"),
) -> Response:
    """The player. What follows an episode costs Plex reads, so the page a person opens leaves
    it ``pending``, as does ``next=later``, which the player asks for to take another page in
    place; it then asks ``next=only`` for that alone. A page fetched otherwise says it."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    if not is_valid_key(rating_key):
        raise HTTPException(status_code=404)
    libraries = lib.scanned_library_ids(conn)
    try:
        plex = open_plex(request, conn)
        item = plex.get_item(rating_key)
    except PlexError as exc:
        # The player has no state of its own for these; a plain page says it.
        ctx = {
            "username": username,
            "is_admin": _is_admin(request, conn, username),
            "back_href": safe_origin(origin) or "/",
            "watch_error": None if isinstance(exc, PlexItemNotFound) else plex_error_code(exc),
        }
        return _render(request, "watch_unavailable.html", ctx)
    if item.type not in ("movie", "episode") or not is_in_libraries(item, libraries):
        raise HTTPException(status_code=404)

    origin = safe_origin(origin)
    next_episode: dict[str, str] | None = None
    next_state = "end"
    missing: str | None = None
    unsure = False
    show_href: str | None = None
    show_key: str | None = None
    film_tmdb_id: int | None = None
    listed: lib.LibraryShow | None = None
    if item.type == "movie":
        movie = lib.find_movie(conn, libraries, rating_key)
        if movie is None:
            raise HTTPException(status_code=404)
        film_tmdb_id = movie.tmdb_id
        title, subtitle = item.title, (str(item.year) if item.year else None)
        back_href = title_path(f"movie-{rating_key}", item.title, year=item.year)
    else:
        show_key = item.grandparent_rating_key or ""
        listed = lib.find_show(conn, libraries, show_key)
        if listed is None:
            raise HTTPException(status_code=404)
        title = item.grandparent_title or listed.title
        subtitle = f"{episode_label(item.parent_index, item.index)} · {item.title}"
        show_href = back_href = title_path(f"show-{show_key}", title, season=item.parent_index)
        if next_part == "later" or (
            next_part != "only" and request.headers.get("sec-fetch-mode") == "navigate"
        ):
            next_state = "pending"
        else:
            next_episode, next_state, found = _following(conn, plex, item, origin)
            unsure = found is NOT_KNOWN
            missing = found if isinstance(found, str) else None
        if next_part == "only":
            return _render(
                request,
                "_watch_player_next.html",
                {
                    "next": next_episode,
                    "next_state": next_state,
                    "missing": missing,
                    "unsure": unsure,
                    "show_href": show_href,
                },
            )

    back_href = origin or back_href
    progress = get_progress(conn, username, [rating_key]).get(rating_key)
    start_s = start_place(conn, username, item, film_tmdb_id, listed, progress, resume == "1")
    # Where the title plays somewhere else it is gone on with from there, however far that is.
    place_s = progress.position_s if progress is not None and progress.played else None
    return _render(
        request,
        "watch_player.html",
        {
            "username": username,
            "item": {
                "rating_key": rating_key,
                "title": title,
                "subtitle": subtitle,
                "duration_s": item.duration_s,
                "show_key": show_key,
            },
            "qualities": quality_rows(item),
            "start_s": start_s,
            "place_s": place_s,
            "on_tv": _is_on_a_tv(conn, username, rating_key),
            "back_href": back_href,
            "next": next_episode,
            "next_state": next_state,
            "missing": missing,
            "unsure": unsure,
            "show_href": show_href,
        },
    )


__all__ = ["router"]
