"""Watch JSON for what lies beyond the library rows: TMDB search of titles not in the
library, the discover rows, a title's detail and a season's episodes, for admins and
viewers alike, and a library title's size, dates and keeps for admins only.

A title is named by a ref: ``movie-<key>`` and ``show-<key>`` for the library,
``tmdb-movie-<id>`` and ``tmdb-tv-<id>`` for TMDB, ``rec-<id>`` for a shared
recommendation and ``pick-<id>`` for one of the person's own, which no one else has.
A malformed ref, or a library ref outside the scanned libraries, is a 404. TMDB not set
up is never an error for the library; Radarr or Sonarr out of reach only leaves out the
download state.
"""

from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.core.format import format_bytes
from mediaman.core.time import now_iso, now_utc, parse_iso_utc
from mediaman.core.title_path import title_path
from mediaman.db import get_db
from mediaman.services import watch_catalog as catalog
from mediaman.services.arr import answer_within
from mediaman.services.arr.state import ACTION_IN_LIBRARY, ACTION_PARTIAL
from mediaman.services.downloads.notifications import has_unsent_notification
from mediaman.services.eviction.config import read_eviction_config
from mediaman.services.eviction.copies import is_fresh
from mediaman.services.eviction.line import ARRIVED_TODAY_FOR
from mediaman.services.infra import disk_cache
from mediaman.services.mail.choices import user_choices
from mediaman.services.mail.provider import load_mailer
from mediaman.services.media_meta.item_enrichment import tidy_summary
from mediaman.services.media_meta.omdb import get_omdb_key, is_key_refused, lookup_ratings
from mediaman.services.media_meta.plex_watch import (
    PlexEpisode,
    PlexError,
    PlexItemNotFound,
    PlexSeason,
    PlexShow,
    PlexWatch,
    is_in_libraries,
)
from mediaman.services.media_meta.tmdb import TmdbClient
from mediaman.services.openai.recommendations.reasons import pick_why
from mediaman.services.openai.recommendations.repository import (
    SuggestionDetail,
    fetch_suggestion_by_id,
)
from mediaman.services.openai.recommendations.taste import disliked_titles
from mediaman.services.openai.recommendations.user_picks import fetch_pick
from mediaman.services.rate_limit import RateLimiter
from mediaman.web.auth.middleware import get_current_admin, get_current_user
from mediaman.web.auth.password_hash import get_user_email, get_user_role
from mediaman.web.repository import seen_titles
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.kept import fetch_keep
from mediaman.web.repository.library_query import (
    FORGIVEN,
    TitleSearch,
    loosened,
    protection_label,
    title_distance,
)
from mediaman.web.repository.search import fetch_ratings_cache, upsert_ratings_cache
from mediaman.web.repository.watch_progress import (
    KeptProgress,
    WatchProgress,
    get_progress,
    kept_place,
    kept_place_by_tmdb_id,
    kept_show_places,
    later,
    set_aside_last_watch,
    show_progress,
)
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.download.confirm import validate_youtube_id
from mediaman.web.routes.search import _enrichment
from mediaman.web.routes.search._enrichment import _QUERY_LIMITER
from mediaman.web.routes.watch import all_titles
from mediaman.web.routes.watch.browse_api import library_items
from mediaman.web.routes.watch.card_marks import (
    card_marks,
    latest_season_out,
    marked,
    scored,
    title_key,
    tmdb_ref,
)
from mediaman.web.routes.watch.pages import (
    _episode_row,
    _primary_episode,
    _season_watched,
    can_download,
    held_show_tmdb_id,
    open_plex,
    play_href,
    plex_error_code,
    poster_url,
    progress_fields,
    resumable,
)
from mediaman.web.routes.watch.title_seasons import (
    ARR_WAIT_S,
    begin_arr_view,
    fill_season_status,
    missing_seasons,
)

logger = logging.getLogger(__name__)

router = APIRouter()

REF_RE = re.compile(
    r"^(movie|show)-[0-9]{1,18}$|^tmdb-(movie|tv)-[0-9]{1,10}$|^(rec|pick)-[0-9]{1,10}$"
)
_SHELF_IDS = frozenset(shelf[0] for shelf in catalog.SHELVES)
# Pages of discover rows TMDB is asked for, apart from the query limit so a long scroll does
# not use up the day's searches. The day's cap is each of the three lists to its end.
_PAGE_LIMITER = RateLimiter(max_attempts=60, window_seconds=60, max_per_day=1500, key="actor")
# Titles whose ratings OMDb is asked for, apart from the query limit (and as tight) so that
# opening a title, which counts there, is not counted twice.
_RATINGS_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=200, key="actor")
# Films whose collection TMDB is asked for, apart from the query limit (and as tight) for the
# same reason.
_COLLECTION_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=200, key="actor")
# Titles a preview asks for before they are opened: most never are, and each can cost Plex a call.
_AHEAD_LIMITER = RateLimiter(max_attempts=20, window_seconds=60, max_per_day=600, key="actor")
# Titles TMDB is asked for in a day, opened or asked for ahead alike, so asking ahead is no way
# round the query limit's day; only an open counts against its minute.
_TITLE_DAY_LIMITER = RateLimiter(max_attempts=200, window_seconds=24 * 60 * 60, key="actor")
# A worker thread waits for the answer.
_TMDB_TIMEOUT_S = 3.0
_RATINGS_TTL = timedelta(days=30)
# OMDb with nothing to give (no rating yet, or the day's quota spent) is asked again the
# next day, not on every open.
_NO_RATINGS_TTL = timedelta(days=1)

# Titles OMDb gave no answer for, and when each may be asked again: one title it cannot
# answer for must not leave the other titles' ratings empty.
_TITLE_PAUSE_SECONDS = 900.0
_TITLE_PAUSE_MAX = 512
_title_paused: dict[tuple[int, str], float] = {}
# Opens run in threads: the map, the streak and the pause below are touched under this lock.
_pause_lock = threading.Lock()
# OMDb down answers no title, and each first open would wait out its timeout: after this many
# different titles in a row with no answer, none is asked for a minute; any answer resets it.
_OUTAGE_STREAK = 3
_OUTAGE_PAUSE_SECONDS = 60.0
_unanswered_streak = 0
_outage_until = 0.0
# A show's Plex reads run on these threads while the request asks TMDB.
_SHOW_READS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="watch-show")


class _OutsideLibraries(Exception):
    """Plex places a title the sync listed outside the scanned libraries."""


def _tmdb_client(request: Request, conn: sqlite3.Connection) -> TmdbClient | None:
    return TmdbClient.from_db(
        conn, request.app.state.config.secret_key, timeout=_TMDB_TIMEOUT_S, retry=False
    )


def _arr(request: Request, conn: sqlite3.Connection) -> catalog.ArrView:
    with answer_within():
        return catalog.arr_view(conn, request.app.state.config.secret_key)


@router.get("/api/watch/search/tmdb")
def api_watch_search_tmdb(
    request: Request, q: str = "", username: str = Depends(get_current_user)
) -> JSONResponse:
    """TMDB titles matching *q* that the library does not hold, and the people it names.
    ``held`` is the library titles among TMDB's that the library's own search does not find,
    as that search answers them."""
    term = q.strip()
    conn = get_db()
    client = _tmdb_client(request, conn)
    if client is None:
        return respond_ok({"tmdb_configured": False, "items": [], "held": [], "people": []})
    if not term:
        return respond_ok({"tmdb_configured": True, "items": [], "held": [], "people": []})
    try:
        # Only a search TMDB is asked for counts against the limit; a cached one is free.
        found = _search_forgiving(client, term, lambda: _QUERY_LIMITER.check(username))
    except (disk_cache.Refused, catalog.TmdbBusy):
        return respond_err("too_many_requests", status=429)
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    libraries = lib.scanned_library_ids(conn)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    arr = _arr(request, conn)
    cards = [card for item in found if (card := catalog.tmdb_card(item, index, arr)) is not None]
    evicted = evicted_marks(
        conn,
        libraries,
        arr,
        {int(str(c["ref"]).rpartition("-")[2]) for c in cards if not c["in_library"]},
        {
            int(str(c["ref"]).rpartition("-")[2])
            for c in cards
            if not c["in_library"] and str(c["ref"]).startswith("tmdb-tv-")
        },
        admin=get_user_role(conn, username) == "admin",
    )
    marks = card_marks(seen_titles.person_marks(conn, username), client)
    refs = dict.fromkeys(cast(str, c["library_ref"]) for c in cards if c["in_library"])
    search = TitleSearch(conn, term)
    held = [
        title
        for ref in refs
        if (title := _library_title(conn, libraries, ref)) is not None
        and search.distance(title.title) is None
    ]
    return respond_ok(
        {
            "tmdb_configured": True,
            "items": scored(
                conn,
                [
                    marked(
                        {
                            **card,
                            **lib.mark_fields(None, set()),
                            "evicted": evicted.get(cast(str, card["ref"])),
                        },
                        marks,
                    )
                    for card in cards
                    if not card["in_library"]
                ],
            ),
            "held": library_items(conn, username, libraries, held),
            "people": catalog.people(found),
        }
    )


def _named(item: Mapping[str, object]) -> str:
    return str(item.get("title") or item.get("name") or "")


def _search_forgiving(
    client: TmdbClient, term: str, allow_fetch: Callable[[], bool]
) -> list[dict[str, object]]:
    """TMDB's search for *term*; where no title it finds holds the words as typed, also for
    them without plurals or punctuation, which TMDB does not forgive. Its own come first."""
    found = catalog.search(client, term, allow_fetch=allow_fetch)
    again = loosened(term)
    if not again or again == term.casefold().strip():
        return found
    if any((d := title_distance(term, _named(r))) is not None and d < FORGIVEN for r in found):
        return found
    try:
        more = catalog.search(client, again, allow_fetch=allow_fetch)
    except (disk_cache.Refused, catalog.TmdbUnavailable):
        return found
    seen = {(r.get("media_type"), r.get("id")) for r in found}
    return found + [r for r in more if (r.get("media_type"), r.get("id")) not in seen]


def _library_title(
    conn: sqlite3.Connection, libraries: list[str], ref: str
) -> lib.LibraryMovie | lib.LibraryShow | None:
    kind, _, key = ref.partition("-")
    find = lib.find_movie if kind == "movie" else lib.find_show
    return find(conn, libraries, key)


_SIMILAR_SHOWN = 12
# How far a title may be from what was typed and still be the one it names, at once: the
# same, the same but for a leading article, or starting with it.
_STARTS_WITH = 2


@router.get("/api/watch/similar")
def api_watch_similar(
    request: Request,
    q: Annotated[str, Query(max_length=catalog.MAX_QUERY_LEN)] = "",
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """The title *q* names, the library's before TMDB's, and the titles TMDB finds like it.
    ``title`` is null where nothing is named by it."""
    term = q.strip()
    conn = get_db()
    client = _tmdb_client(request, conn)
    if client is None:
        return respond_ok({"tmdb_configured": False, "title": None, "items": []})
    libraries = lib.scanned_library_ids(conn)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    allow = lambda: _QUERY_LIMITER.check(username)  # noqa: E731
    found: list[dict[str, object]] = []
    try:
        named = _named_title(request, conn, client, username, index, term, allow) if term else None
        if named is not None:
            found = catalog.similar(client, named["tmdb_kind"], named["tmdb_id"], allow_fetch=allow)
    except (disk_cache.Refused, catalog.TmdbBusy):
        return respond_err("too_many_requests", status=429)
    except catalog.TitleNotFound:
        pass
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    if named is None:
        return respond_ok({"tmdb_configured": True, "title": None, "items": []})
    own = (named["tmdb_kind"], named["tmdb_id"])
    [cards] = _discover_cards(
        request,
        conn,
        client,
        username,
        [[r for r in found if (r.get("media_type"), r.get("id")) != own]],
    )
    marks = card_marks(seen_titles.person_marks(conn, username), client)
    shown = cards[:_SIMILAR_SHOWN]
    for card in shown:
        ref = card["library_ref"]
        if isinstance(ref, str) and ref.startswith("show-"):
            show = lib.find_show(conn, libraries, ref.removeprefix("show-"))
            card["season_count"] = (show.season_count or None) if show else None
    return respond_ok(
        {
            "tmdb_configured": True,
            "title": {
                **{k: v for k, v in named.items() if not k.startswith("tmdb_")},
                # A library title's ref does not say it; a question names it by it.
                "tmdb_id": named["tmdb_id"],
            },
            "items": scored(conn, [marked(c, marks) for c in shown]),
        }
    )


def _named_title(
    request: Request,
    conn: sqlite3.Connection,
    client: TmdbClient,
    username: str,
    index: catalog.LibraryIndex,
    term: str,
    allow: Callable[[], bool],
) -> dict[str, Any] | None:
    """The title *term* names, with its TMDB kind and id: the library's that TMDB knows where
    its name is *term* or starts with it; else the closest of TMDB's, its first of those as close; else
    the closest of the library's. A library title that only holds the words, or is forgiven
    them, may be another than the one meant ("up" is in "Superbad")."""
    by_ref = {
        ref: (kind, tmdb_id)
        for kind, refs in (("movie", index.movies_by_tmdb), ("tv", index.shows_by_tmdb))
        for tmdb_id, ref in refs.items()
    }
    libraries = lib.scanned_library_ids(conn)
    found, _ = lib.search_library(conn, libraries, term, 5)
    own: dict[str, Any] | None = None
    for title in found:
        movie = isinstance(title, lib.LibraryMovie)
        ref = f"{'movie' if movie else 'show'}-{title.key}"
        known = by_ref.get(ref) or (
            ("movie" if movie else "tv", title.tmdb_id) if title.tmdb_id else None
        )
        if known is None:
            continue
        [shown] = library_items(conn, username, libraries, [title])
        own = {
            "ref": ref,
            "library_ref": ref,
            "title": title.title,
            "kind": "movie" if movie else "show",
            "year": title.year,
            "poster_url": shown.get("poster_url"),
            "tmdb_kind": known[0],
            "tmdb_id": known[1],
        }
        break
    distance = title_distance(term, own["title"]) if own else None
    if own and distance is not None and distance <= _STARTS_WITH:
        return own
    close = [
        (d, item)
        for item in _search_forgiving(client, term, allow)
        if item.get("media_type") in ("movie", "tv")
        and (d := title_distance(term, _named(item))) is not None
    ]
    # A stable sort: of titles as close, TMDB's first.
    for _, item in sorted(close, key=lambda found: found[0]):
        kind, tmdb_id = item.get("media_type"), item.get("id")
        card = catalog.tmdb_card(item, index, _arr(request, conn))
        if card is None:
            continue
        return {
            **{k: card[k] for k in ("ref", "library_ref", "title", "kind", "year", "poster_url")},
            "tmdb_kind": kind,
            "tmdb_id": tmdb_id,
        }
    return own


@router.get("/api/watch/discover")
def api_watch_discover(
    request: Request,
    row: str | None = None,
    page: int = Query(2, ge=2, le=catalog.MAX_PAGE),
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Trending this week, Popular movies and Popular TV, each card marked when the
    library holds it; with *row*, a later page of that one row instead. ``next_page`` is
    the page to go on with, or None at the end of the list."""
    if row is not None and row not in _SHELF_IDS:
        return not_found()
    conn = get_db()
    client = _tmdb_client(request, conn)
    if client is None:
        return respond_ok({"tmdb_configured": False, "stale": False, "rows": []})
    if row is not None:
        return _discover_page(request, conn, client, row, page, username)
    try:
        shelves = catalog.discover_shelves(client)
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    cards = _discover_cards(request, conn, client, username, [items for _, _, items in shelves])
    marks = card_marks(seen_titles.person_marks(conn, username), client)
    rows = [
        {
            "id": shelf_id,
            "title": title,
            "items": scored(conn, [marked(card, marks) for card in _postered(row_cards)]),
            "next_page": 2,
        }
        for (shelf_id, title, _), row_cards in zip(shelves, cards, strict=True)
    ]
    return respond_ok({"tmdb_configured": True, "stale": False, "rows": rows})


def evicted_marks(
    conn: sqlite3.Connection,
    libraries: list[str],
    arr: catalog.ArrView | None,
    tmdb_ids: Collection[int],
    show_ids: Collection[int] = (),
    *,
    admin: bool = False,
) -> dict[str, dict[str, Any]]:
    """By TMDB ref, what the card of an evicted film or show of *tmdb_ids* says of it: the
    seasons evicted, when, its step on the way back and what its Download again posts.
    *show_ids* are those of *tmdb_ids* that are shows, whose seasons may have been removed
    under the TVDB id Sonarr holds them by alone."""
    if not tmdb_ids:
        return {}
    tvdb_ids = {t for i in show_ids if arr and (t := arr.tvdb_id(i))}
    groups = all_titles.evicted_groups(
        lib.evicted_titles(conn, libraries, tmdb_ids=tmdb_ids, tvdb_ids=tvdb_ids),
        arr,
        read_eviction_config(conn).keep_free_gb,
        admin=admin,
    )
    return {
        f"tmdb-{'tv' if g['seasons'] else 'movie'}-{g['tmdb_id']}": {
            k: g[k] for k in ("seasons", "at", "size", "for", "step", "pct", "request")
        }
        for g in reversed(groups)
        if g["tmdb_id"]
    }


def held_fields(
    conn: sqlite3.Connection, username: str, libraries: list[str]
) -> Callable[[str | None], dict[str, object]]:
    """What a TMDB title's card says of the library title it is, by that title's ref:
    *username*'s mark."""
    seen = lib.seen_refs(conn, username, libraries)

    def fields(ref: str | None) -> dict[str, object]:
        return lib.mark_fields(ref, seen)

    return fields


def _discover_cards(
    request: Request,
    conn: sqlite3.Connection,
    client: TmdbClient,
    username: str,
    shelves: Sequence[Sequence[Mapping[str, object]]],
) -> list[list[dict[str, object]]]:
    """The cards of each of *shelves*, marked with what the library holds, when it leaves and
    what *username* has seen."""
    libraries = lib.scanned_library_ids(conn)
    index = catalog.library_index(conn, client, libraries, lib.library_movies, lib.library_shows)
    arr = _arr(request, conn)
    held = held_fields(conn, username, libraries)
    cards = [[catalog.tmdb_card(item, index, arr) for item in items] for items in shelves]
    return [[{**c, **held(cast(str | None, c["library_ref"]))} for c in row if c] for row in cards]


def _discover_page(
    request: Request,
    conn: sqlite3.Connection,
    client: TmdbClient,
    row: str,
    page: int,
    username: str,
) -> JSONResponse:
    try:
        # Only a page TMDB is asked for counts against the limit; a cached one is free.
        found, next_page = catalog.discover_page(
            client, row, page, allow_fetch=lambda: _PAGE_LIMITER.check(username)
        )
    except (disk_cache.Refused, catalog.TmdbBusy):
        return respond_err("too_many_requests", status=429)
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    [cards] = _discover_cards(request, conn, client, username, [found])
    marks = card_marks(seen_titles.person_marks(conn, username), client)
    items = scored(conn, [marked(card, marks) for card in _postered(cards)])
    return respond_ok({"tmdb_configured": True, "items": items, "next_page": next_page})


def _postered(cards: list[dict[str, object]]) -> list[dict[str, object]]:
    """A discover row suggests no title it cannot show a poster of."""
    return [card for card in cards if card["poster_url"]]


def _title_is_paused(pause_key: tuple[int, str]) -> bool:
    with _pause_lock:
        now = time.monotonic()
        return now < _outage_until or now < _title_paused.get(pause_key, 0.0)


def _note_answer() -> None:
    global _unanswered_streak
    with _pause_lock:
        _unanswered_streak = 0


def _pause_title(pause_key: tuple[int, str]) -> None:
    global _unanswered_streak, _outage_until
    with _pause_lock:
        now = time.monotonic()
        if _title_paused.get(pause_key, 0.0) > now:
            return
        if len(_title_paused) >= _TITLE_PAUSE_MAX:
            for k in [k for k, until in _title_paused.items() if until <= now]:
                del _title_paused[k]
            while len(_title_paused) >= _TITLE_PAUSE_MAX:
                del _title_paused[next(iter(_title_paused))]
        _title_paused.pop(pause_key, None)
        _title_paused[pause_key] = now + _TITLE_PAUSE_SECONDS
        _unanswered_streak += 1
        if _unanswered_streak >= _OUTAGE_STREAK:
            _unanswered_streak = 0
            _outage_until = now + _OUTAGE_PAUSE_SECONDS


def _held_ratings(
    conn: sqlite3.Connection, media_type: str, tmdb_id: int
) -> tuple[dict[str, str], bool]:
    """The ratings held of a title ("movie" or "tv"), and whether they need no asking."""
    now = now_utc()
    for row in fetch_ratings_cache(conn, [(tmdb_id, media_type)]):
        cached = {"imdb": row.imdb_rating, "rt": row.rt_rating, "metascore": row.metascore}
        found = {k: v for k, v in cached.items() if v}
        ttl = _RATINGS_TTL if found else _NO_RATINGS_TTL
        return found, row.fetched_at >= (now - ttl).isoformat()
    return {}, False


def _omdb_key_to_ask(
    conn: sqlite3.Connection, secret_key: str, pause_key: tuple[int, str]
) -> str | None:
    """OMDb's key; None when it has none, was refused, or OMDb or the title is paused."""
    omdb_key = get_omdb_key(conn, secret_key)
    if not omdb_key or is_key_refused(omdb_key) or time.monotonic() < _enrichment._paused_until:
        return None
    return None if _title_is_paused(pause_key) else omdb_key


def _ratings(
    conn: sqlite3.Connection,
    secret_key: str,
    kind: str,
    tmdb_id: int,
    title: str,
    year: int | None,
    allow_fetch: Callable[[], bool],
) -> dict[str, str]:
    """OMDb's IMDb, Rotten Tomatoes and Metascore ratings, from the ratings cache when fresh;
    none when OMDb has no key, is paused, or would be asked and *allow_fetch* says no. A title
    OMDb gave no answer for is not asked again for 15 minutes; search's whole-round pause is
    obeyed here but never set. An answer with
    nothing in it is cached too, for a shorter time, but only when OMDb answered: a timeout
    or a spent quota caches nothing and leaves the ratings already held (old ones are shown
    in its place)."""
    media_type = "movie" if kind == "movie" else "tv"
    held, fresh = _held_ratings(conn, media_type, tmdb_id)
    if fresh:
        return held
    pause_key = (tmdb_id, media_type)
    omdb_key = _omdb_key_to_ask(conn, secret_key, pause_key)
    if omdb_key is None or not allow_fetch():
        return held
    data = lookup_ratings(title, year, media_type, omdb_key=omdb_key)
    if data is None:
        _pause_title(pause_key)
        return held
    _note_answer()
    try:
        upsert_ratings_cache(
            conn,
            [
                (
                    tmdb_id,
                    media_type,
                    data.get("imdb"),
                    data.get("rt"),
                    data.get("metascore"),
                    now_iso(),
                )
            ],
        )
    except sqlite3.Error:
        logger.warning("watch: ratings_cache write failed", exc_info=True)
    return {**held, **data}


def _rating_fields(ratings: Mapping[str, str], tmdb_rating: float | None) -> dict[str, Any]:
    return {
        "imdb": ratings.get("imdb"),
        "rt": ratings.get("rt"),
        "tmdb": tmdb_rating,
        "metascore": ratings.get("metascore"),
    }


def _payload(ref: str, kind: str, tmdb_configured: bool) -> dict[str, Any]:
    return {
        "ref": ref,
        "kind": kind,
        "in_library": False,
        "library_ref": None,
        **lib.mark_fields(None, set()),
        "tmdb_ref": None,
        "title": "",
        "year": None,
        "year_end": None,
        "runtime_min": None,
        "season_count": None,
        "genres": [],
        "genre_refs": [],
        "certificate": None,
        "tagline": None,
        "overview": "",
        "backdrop_url": None,
        "poster_url": None,
        "director": None,
        "director_id": None,
        "ratings": {"imdb": None, "rt": None, "tmdb": None, "metascore": None},
        "ratings_pending": False,
        "cast": [],
        "in_collection": False,
        "trailer_key": None,
        "reason": None,
        "why": None,
        "ai_pick": False,
        "because_of": [],
        "play": None,
        # Of a library title: "gone" when Plex no longer has it, else as ``plex_error_code``.
        "plex_error": None,
        # Of a film evicted for room and not back: when, what for and its step on the way back;
        # of a show, each season so evicted.
        "evicted": None,
        "evicted_seasons": [],
        # The download button reads Download again.
        "download_again": False,
        "seasons": [],
        "episodes": [],
        "more_seasons": [],
        "seasons_pending": False,
        "also_starts": [],
        "seasons_request": None,
        "download": None,
        "tmdb_configured": tmdb_configured,
    }


def _apply_tmdb(
    out: dict[str, Any],
    request: Request,
    conn: sqlite3.Connection,
    client: TmdbClient,
    kind: str,
    tmdb_id: int,
) -> dict[str, Any]:
    """Fill *out* from TMDB and the ratings held, as ``_fill_fields``; returns the TMDB
    fields. Raises TmdbUnavailable."""
    fields = catalog.details(client, kind, tmdb_id)
    _fill_fields(out, request, conn, kind, tmdb_id, fields)
    return fields


def _fill_fields(
    out: dict[str, Any],
    request: Request,
    conn: sqlite3.Connection,
    kind: str,
    tmdb_id: int,
    fields: dict[str, Any],
) -> None:
    """Fill *out* from the TMDB *fields* and the ratings held, keeping any title, overview and
    poster already set from Plex. OMDb is never waited for here: ``ratings_pending`` says that
    it is to be asked, which the title's ratings do."""
    for name in (
        "year",
        "year_end",
        "runtime_min",
        "season_count",
        "genres",
        "genre_refs",
        "certificate",
        "tagline",
        "backdrop_url",
        "director",
        "director_id",
        "cast",
    ):
        if fields[name] or out[name] in (None, []):
            out[name] = fields[name]
    for name in ("title", "overview", "poster_url"):
        out[name] = out[name] or fields[name]
    # Held details may be from before the collection was.
    out["in_collection"] = fields.get("collection_id") is not None
    out["trailer_key"] = validate_youtube_id(fields["trailer_key"])
    media_type = "movie" if kind == "movie" else "tv"
    held, fresh = _held_ratings(conn, media_type, tmdb_id)
    out["ratings"] = _rating_fields(held, fields["tmdb_rating"])
    out["ratings_pending"] = (
        not fresh
        and _omdb_key_to_ask(conn, request.app.state.config.secret_key, (tmdb_id, media_type))
        is not None
    )


def _movie_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    is_admin: bool,
    libraries: list[str],
    movie: lib.LibraryMovie,
) -> dict[str, Any]:
    ref = f"movie-{movie.key}"
    client = _tmdb_client(request, conn)
    out = _payload(ref, "movie", client is not None)
    out.update(
        in_library=True, library_ref=ref, title=movie.title, poster_url=poster_url(movie.key)
    )
    progress = get_progress(conn, username, [movie.key]).get(movie.key)
    seen = (progress is not None and progress.seen) or (
        movie.key in seen_titles.seen_films(conn, username, libraries)
    )
    out.update(lib.mark_fields(ref, {ref} if seen else set()))
    out["tmdb_ref"] = tmdb_ref(title_key("movie", movie.tmdb_id))
    try:
        item = open_plex(request, conn).get_item(movie.key)
    except PlexError as exc:
        item = None
        out["plex_error"] = _plex_error(exc)
    if item is not None and (item.type != "movie" or not is_in_libraries(item, libraries)):
        raise _OutsideLibraries(movie.key)
    if item is not None:
        out.update(
            title=item.title or movie.title,
            year=item.year,
            overview=item.summary,
            runtime_min=round(item.duration_s / 60) or None,
        )
        origin = title_path(ref, out["title"], year=item.year)
        if progress is not None and resumable(progress):
            pct, left = progress_fields(progress)
            out["play"] = {
                "label": "Resume",
                "href": play_href(movie.key, resume=True, origin=origin),
                "progress_pct": pct,
                "minutes_left": left,
            }
        else:
            out["play"] = {
                "label": "Play",
                "href": play_href(movie.key, origin=origin),
                "progress_pct": None,
                "minutes_left": None,
            }
            # Back from an eviction before the scan gives their place back.
            if progress is None and movie.tmdb_id:
                place = kept_place_by_tmdb_id(conn, username, movie.tmdb_id)
                out["kept_place"] = None if place is None else int(place)
    if client is not None and movie.tmdb_id:
        with contextlib.suppress(catalog.TmdbUnavailable):
            _apply_tmdb(out, request, conn, client, "movie", movie.tmdb_id)
    return out


def _plex_error(exc: PlexError) -> str:
    return "gone" if isinstance(exc, PlexItemNotFound) else plex_error_code(exc)


def _show_tmdb_id(
    request: Request, conn: sqlite3.Connection, client: TmdbClient, listed: lib.LibraryShow
) -> int | None:
    own, _year = catalog.library_ids(conn).get(f"show-{listed.key}", (None, None))
    if own or not listed.tvdb_id:
        return own
    return _arr(request, conn).tmdb_id_for_tvdb(listed.tvdb_id) or catalog.tmdb_id_for_tvdb(
        client, listed.tvdb_id
    )


def _is_described(season: PlexSeason, episodes: Sequence[PlexEpisode]) -> bool:
    return bool(season.summary) and all(e.summary and e.aired for e in episodes)


def _tmdb_season(
    client: TmdbClient, tmdb_id: int, number: int, episodes: Sequence[PlexEpisode], *, wait: bool
) -> dict[str, Any] | None:
    """What TMDB says of the season, with only the episodes it has at the same number as Plex;
    None when it has none so, or no answer. Raises as ``catalog.season`` when it is not to
    *wait*."""
    try:
        found = catalog.season(client, tmdb_id, number, wait=wait)
    except catalog.TmdbUnavailable:
        return None
    if not found:
        return None
    told = found["episodes"]
    own_dates = _single([e.aired for e in episodes]) & _single([t["aired"] for t in told.values()])
    pairs = [(e, told[str(e.index)]) for e in episodes if str(e.index) in told]
    same = {str(e.index): t for e, t in pairs if _is_same_episode(e, t, own_dates)}
    if not same:
        return None
    # A season in another order still has an episode or two in their place by chance.
    compared = sum(bool((e.title and t["title"]) or (e.aired and t["aired"])) for e, t in pairs)
    about = found if len(same) * 2 > compared else {"overview": "", "aired": None}
    return {"overview": about["overview"], "aired": about["aired"], "episodes": same}


def _single(dates: Sequence[str | None]) -> set[str]:
    """The dates that stand there once."""
    return {d for d, times in Counter(dates).items() if d and times == 1}


_UNITS = "one|two|three|four|five|six|seven|eight|nine"
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
# "Episode 4", "Chapter Two", "Part III", as ``catalog.normalise_title`` leaves them.
_NUMBERED_RE = re.compile(
    rf"\w+ (?:\d+|[ivx]+|{_UNITS}|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
    rf"|eighteen|nineteen|(?:{_TENS})(?: (?:{_UNITS}))?)"
)


def _is_same_episode(
    episode: PlexEpisode, told: Mapping[str, Any], own_dates: Collection[str]
) -> bool:
    """Shows are ordered in more than one way: one number can be two episodes. *own_dates*: those
    of one episode alone."""
    same_date = episode.aired == told["aired"]
    if same_date and episode.aired in own_dates:
        return True
    name = catalog.normalise_title(episode.title)
    if not name or name != catalog.normalise_title(told["title"]):
        return False
    # "Episode 4" is the fourth in every order.
    numbered = _NUMBERED_RE.fullmatch(name) is not None
    return same_date or not (numbered and episode.aired and told["aired"])


def _season_about(
    season: PlexSeason, episodes: Sequence[PlexEpisode], found: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The season's own words and first year, from Plex, else from TMDB (*found*)."""
    dates = [e.aired for e in episodes if e.aired]
    aired = min(dates) if dates else found["aired"] if found else None
    return {
        "summary": season.summary or (found["overview"] if found else ""),
        "year": int(aired[:4]) if aired else None,
    }


def _described_rows(
    episodes: Sequence[PlexEpisode],
    progress: Mapping[str, WatchProgress],
    origin: str,
    found: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """The rows of a season, each with its description and air date, as ``_season_about``."""
    told = found["episodes"] if found else {}
    rows = []
    for e in episodes:
        theirs = told.get(str(e.index), {})
        rows.append(
            {
                **_episode_row(e, progress.get(e.rating_key), origin),
                **_kept_at(progress.get(e.rating_key)),
                "summary": e.summary or theirs.get("overview", ""),
                "aired": e.aired or theirs.get("aired"),
            }
        )
    return rows


def _key_of(play: Mapping[str, str]) -> str:
    found = re.search(r"/watch/play/([A-Za-z0-9]+)", play.get("href", ""))
    return found.group(1) if found else ""


def _kept_at(progress: WatchProgress | None) -> dict[str, int]:
    """Where to start an episode whose progress is set aside and not yet given back."""
    if isinstance(progress, KeptProgress) and resumable(progress):
        return {"kept_place": int(progress.position_s)}
    return {}


def _with_kept(
    progress: dict[str, WatchProgress],
    kept: Mapping[tuple[int, int], KeptProgress],
    episodes: Sequence[PlexEpisode],
    season: int,
    show_key: str,
) -> None:
    """Add to *progress* what was set aside for *episodes* of *season* that it has none for."""
    for e in episodes:
        was = kept.get((season, e.index))
        if was is not None and e.rating_key not in progress:
            progress[e.rating_key] = replace(was, rating_key=e.rating_key, show_rating_key=show_key)


def _read_show(
    plex: PlexWatch,
    show_key: str,
    libraries: list[str],
    progress: dict[str, WatchProgress],
    origin: str,
    counted: lib.ShowSeen | None,
    kept: Mapping[tuple[int, int], KeptProgress],
) -> tuple[
    PlexShow,
    dict[str, str] | None,
    PlexSeason | None,
    list[PlexEpisode],
    dict[str, list[PlexEpisode]],
]:
    """What a show's title reads of Plex: the show, its main button, the season it opens on
    with that season's episodes, and every season's episodes read on the way, by season key."""
    show = plex.get_show(show_key)
    if not is_in_libraries(show, libraries):
        raise _OutsideLibraries(show_key)
    episodes_cache: dict[str, list[PlexEpisode]] = {}
    if show.seasons and show.last_episodes is not None:
        episodes_cache[show.seasons[-1].rating_key] = show.last_episodes

    def episodes_of(season_key: str) -> list[PlexEpisode]:
        if season_key not in episodes_cache:
            episodes_cache[season_key] = plex.get_season_episodes(season_key)
        return episodes_cache[season_key]

    # Their seasons are read first, so the place they left is found among the episodes' keys.
    for s in show.seasons:
        if any(n == s.index for n, _ in kept):
            _with_kept(progress, kept, episodes_of(s.rating_key), s.index, show_key)
    primary, primary_season = _primary_episode(plex, show, progress, episodes_of, origin, counted)
    selected = next((s for s in show.seasons if s.index == primary_season), None)
    if selected is None and show.seasons:
        selected = show.seasons[0]
    episodes = episodes_of(selected.rating_key) if selected else []
    return show, primary, selected, episodes, episodes_cache


def _show_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    is_admin: bool,
    libraries: list[str],
    listed: lib.LibraryShow,
) -> dict[str, Any]:
    ref = f"show-{listed.key}"
    client = _tmdb_client(request, conn)
    out = _payload(ref, "show", client is not None)
    out.update(
        in_library=True,
        library_ref=ref,
        title=listed.title,
        poster_url=poster_url(listed.key),
        season_count=listed.season_count or None,
    )
    counted = lib.show_seen(conn, username, libraries, show_key=listed.key).get(listed.key)
    out.update(lib.mark_fields(ref, {ref} if counted and counted.watched else set()))
    out["tmdb_ref"] = tmdb_ref(title_key("tv", listed.tmdb_id))
    tmdb_seasons: list[dict[str, Any]] = []
    arr_view = begin_arr_view(conn, request.app.state.config.secret_key)
    origin = title_path(ref, listed.title)
    progress = seen_titles.with_covered(
        conn, username, libraries, listed.key, show_progress(conn, username, listed.key)
    )
    kept = kept_show_places(conn, username, listed.tvdb_id, held_show_tmdb_id(conn, listed))
    reading: Future[Any] | None = None
    show: PlexShow | None = None
    try:
        plex = open_plex(request, conn)
        reading = _SHOW_READS.submit(
            _read_show, plex, listed.key, libraries, progress, origin, counted, kept
        )
    except PlexError as exc:
        out["plex_error"] = _plex_error(exc)
    # TMDB is asked while Plex is read.
    tmdb_id = _show_tmdb_id(request, conn, client, listed) if client is not None else None
    fields: dict[str, Any] | None = None
    if client is not None and tmdb_id is not None:
        with contextlib.suppress(catalog.TmdbUnavailable):
            fields = catalog.details(client, "tv", tmdb_id)
    if reading is not None:
        try:
            show, primary, selected, episodes, episodes_cache = reading.result()
        except PlexError as exc:
            out["plex_error"] = _plex_error(exc)
    if show is not None:
        season_watched = {
            s.rating_key: _season_watched(episodes_cache.get(s.rating_key), progress, counted, s)
            for s in show.seasons
        }
        out.update(
            watched=bool(season_watched) and all(season_watched.values()),
            title=show.title or listed.title,
            year=show.year_first,
            year_end=show.year_last if show.year_last != show.year_first else None,
            overview=show.summary,
            genres=[show.genre] if show.genre else [],
            season_count=len(show.seasons) or None,
            play={
                **primary,
                "progress_pct": None,
                "minutes_left": None,
                **_kept_at(progress.get(_key_of(primary))),
            }
            if primary
            else None,
            seasons=[
                {
                    "number": s.index,
                    "name": s.title or f"Season {s.index}",
                    "episode_count": len(episodes_cache[s.rating_key])
                    if s.rating_key in episodes_cache
                    else s.episode_count,
                    "in_library": True,
                    "selected": s is selected,
                    "key": s.rating_key,
                    "watched": season_watched[s.rating_key],
                    **_season_about(s, episodes_cache.get(s.rating_key, ()), None),
                }
                for s in show.seasons
            ],
            episodes=_described_rows(episodes, progress, origin, None),
        )
    if client is not None and tmdb_id is not None and fields is not None:
        _fill_fields(out, request, conn, "tv", tmdb_id, fields)
        counts = {s["number"]: s["episode_count"] for s in fields["tmdb_seasons"]}
        for season in out["seasons"]:
            if season["episode_count"] is None:
                season["episode_count"] = counts.get(season["number"])
        if show is not None and selected is not None:
            found = None
            if not _is_described(selected, episodes):
                try:
                    found = _tmdb_season(client, tmdb_id, selected.index, episodes, wait=False)
                except disk_cache.Refused:
                    out["words_pending"] = True
            for season in out["seasons"]:
                if season["selected"]:
                    season.update(_season_about(selected, episodes, found))
            out["episodes"] = _described_rows(episodes, progress, origin, found)
        tmdb_seasons = fields["tmdb_seasons"]
        if show is not None:
            out["more_seasons"] = missing_seasons(out["seasons"], tmdb_seasons)
    arr = arr_view()
    fill_season_status(
        out,
        conn,
        arr,
        username,
        tmdb_id=tmdb_id,
        tvdb_id=listed.tvdb_id,
        tmdb_seasons=tmdb_seasons,
    )
    fill_evicted(
        out,
        conn,
        libraries,
        arr,
        kind="tv",
        tmdb_id=tmdb_id,
        tvdb_id=listed.tvdb_id,
        admin=is_admin,
    )
    return out


def fill_evicted(
    out: dict[str, Any],
    conn: sqlite3.Connection,
    libraries: list[str],
    arr: catalog.ArrView | None,
    *,
    kind: str,
    tmdb_id: int | None,
    tvdb_id: int | None = None,
    username: str | None = None,
    admin: bool = False,
) -> None:
    """What of the title was evicted for room and is not back: a film's ``evicted``, which
    makes its button Download again, or a show's ``evicted_seasons``; each step as *arr* has it,
    without which it is only evicted or queued. Given *username*, a film's ``kept_place`` is
    where they left it, in seconds, or None where they have no place in it to go back to."""
    if tmdb_id is None and tvdb_id is None:
        return
    keep_free = read_eviction_config(conn).keep_free_gb
    found = lib.evicted_titles(
        conn,
        libraries,
        tmdb_ids=[tmdb_id] if tmdb_id is not None else [],
        tvdb_ids=[tvdb_id] if tvdb_id is not None and kind != "movie" else [],
    )
    for e in found:
        if kind == "movie" and e.season_number is None and e.tmdb_id == tmdb_id:
            place = kept_place(conn, username, e.media_key) if username else None
            out["evicted"] = all_titles.evicted_fields(e, arr, keep_free, admin=admin) | {
                "request": all_titles.again_request(e.title, e.tmdb_id),
                "kept_place": None if place is None else int(place),
            }
            out["download_again"] = True
            return
        is_of_show = (tvdb_id and e.tvdb_id == tvdb_id) or (tmdb_id and e.tmdb_id == tmdb_id)
        if kind != "movie" and e.season_number is not None and is_of_show:
            out["evicted_seasons"].append(all_titles.evicted_fields(e, arr, keep_free, admin=admin))
    out["evicted_seasons"].sort(key=lambda f: f["season"])


def _tmdb_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    client: TmdbClient,
    ref: str,
    kind: str,
    tmdb_id: int,
    download_url: str | None,
    allow_fetch: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """A TMDB title (*kind* "movie" or "tv"). Raises TmdbUnavailable, and disk_cache.Refused
    when TMDB would be asked and *allow_fetch* says no."""
    arr = begin_arr_view(conn, request.app.state.config.secret_key)
    fields = catalog.details(client, kind, tmdb_id, allow_fetch=allow_fetch)
    return _title_of_fields(
        request, conn, username, client, ref, kind, tmdb_id, download_url, fields, arr
    )


def _title_of_fields(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    client: TmdbClient | None,
    ref: str,
    kind: str,
    tmdb_id: int,
    download_url: str | None,
    fields: dict[str, Any],
    begun: Callable[[], catalog.ArrView] | None = None,
) -> dict[str, Any]:
    """The title's answer; *begun* collects the Radarr and Sonarr view begun before TMDB was
    asked. A slow one does not hold the page: its download state comes on a later answer."""
    out = _payload(ref, "movie" if kind == "movie" else "show", client is not None)
    _fill_fields(out, request, conn, kind, tmdb_id, fields)
    secret = request.app.state.config.secret_key
    arr = begun() if begun else catalog.arr_view(conn, secret, wait_s=ARR_WAIT_S)
    index = catalog.library_index(
        conn, client, lib.scanned_library_ids(conn), lib.library_movies, lib.library_shows
    )
    library_ref = index.library_ref(
        kind, tmdb_id, fields["title"], arr, year=fields["year"], tvdb_id=fields["tvdb_id"]
    )
    if library_ref is not None:
        seen = lib.seen_refs(conn, username, lib.scanned_library_ids(conn))
        out.update(in_library=True, library_ref=library_ref, **lib.mark_fields(library_ref, seen))
    own = seen_titles.person_marks(conn, username)
    title = (kind, tmdb_id)
    out["tmdb_ref"] = tmdb_ref(title)
    if title in own.seen and library_ref is None:
        latest = latest_season_out(fields, now_utc().date()) if kind == "tv" else None
        out["watched"] = title not in own.partly and (
            latest is None or latest <= (own.seen[title] or 0)
        )
    if kind == "tv":
        held = arr.seasons_with_files(tmdb_id)
        out["seasons"] = [
            {
                **s,
                "in_library": s["number"] in held,
                "selected": False,
                "key": None,
                "watched": False,
            }
            for s in fields["tmdb_seasons"]
        ]
        fill_season_status(
            out,
            conn,
            arr,
            username,
            tmdb_id=tmdb_id,
            tvdb_id=fields["tvdb_id"],
            tmdb_seasons=fields["tmdb_seasons"],
            download_url=download_url,
        )
        if library_ref is None:
            out["sonarr_tracked"] = arr.sonarr_tracked(tmdb_id)
    if library_ref is None or kind == "tv":
        fill_evicted(
            out,
            conn,
            lib.scanned_library_ids(conn),
            arr,
            kind=kind,
            tmdb_id=tmdb_id,
            tvdb_id=fields["tvdb_id"],
            username=username,
            admin=get_user_role(conn, username) == "admin",
        )
    if library_ref is None and can_download(conn, secret)["movie" if kind == "movie" else "show"]:
        state, pct = arr.state(kind, tmdb_id)
        # Radarr and Sonarr count as downloading what waits its turn. Any title whose queue
        # entries all wait reads queued, as the Downloads page says, with or without an eviction.
        waiting: set[int] = (
            arr.caches.get("radarr_queue_waiting", set())
            if kind == "movie"
            else arr.caches.get("sonarr_queue_waiting", set())
        )
        if state == "downloading" and tmdb_id in waiting:
            state = "queued"
        if (out["evicted"] or out["evicted_seasons"]) and state in (
            ACTION_IN_LIBRARY,
            ACTION_PARTIAL,
        ):
            # A file in that the library does not hold yet: the page says "Almost ready" from the
            # evicted step, not Play, which it cannot yet do.
            state = None
        request_body: dict[str, Any] = (
            {"url": download_url}
            if download_url
            else {
                "url": "/api/search/download",
                "body": {"media_type": kind, "tmdb_id": tmdb_id, "title": out["title"]},
            }
        )
        service = "radarr" if kind == "movie" else "sonarr"
        email = get_user_email(conn, username)
        choices = user_choices(conn, username)
        # Whether a ready email will reach this person: with an address and the choice on. None
        # where the server sends no mail, so the page says nothing of email.
        mail: str | None = None
        if load_mailer(conn, secret) is not None:
            mail = "none" if email is None else "on" if choices and choices["ready"] else "off"
        out["download"] = {
            "state": state,
            "pct": pct,
            "answered": arr.answers_for(kind),
            "notify": email is not None
            and has_unsent_notification(
                conn,
                email=email,
                username=username,
                service=service,
                tmdb_id=tmdb_id,
                tvdb_id=(fields["tvdb_id"] or arr.tvdb_id(tmdb_id)) if kind == "tv" else None,
            ),
            "mail": mail,
            "service": service,
            "tmdb_id": tmdb_id,
            # An evicted film comes back by Download again, which anyone may press.
            "request": out["evicted"]["request"]
            if out["evicted"] and not download_url
            else request_body,
        }
    return out


def _held_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    is_admin: bool,
    libraries: list[str],
    ref: str,
) -> dict[str, Any] | None:
    """The library title *ref*; None when it is not in the scanned libraries."""
    listed = _library_title(conn, libraries, ref)
    if listed is None:
        return None
    try:
        if isinstance(listed, lib.LibraryMovie):
            return _movie_title(request, conn, username, is_admin, libraries, listed)
        return _show_title(request, conn, username, is_admin, libraries, listed)
    except _OutsideLibraries:
        return None


def _with_facts_ahead(
    conn: sqlite3.Connection, libraries: list[str], title: dict[str, Any] | None, admin: str
) -> dict[str, Any] | None:
    """*title*, given what of the facts *admin* will be shown takes room, for their
    placeholder: whether a keep holds it (its Cleanup row then has no line of why), whether
    they watched it last (Last watched has one), and of an evicted film whether a date it came
    is kept and its Evicted row says what for."""
    if title is None:
        return None
    try:
        facts = _admin_facts(conn, libraries, title.get("library_ref") or title["ref"], admin)
    except Exception:  # rationale: a hint for a placeholder must never cost the title itself.
        logger.warning("watch: the facts could not be read ahead of a title", exc_info=True)
        return title
    if facts is not None:
        keep, evicted = facts["keep"], facts["evicted"]
        title["facts_ahead"] = {
            "kept": bool(keep and keep["state"] != "none"),
            "watched_by_you": bool(facts.get("last_watched_by_you")),
            "added": facts["added"] is not None,
            "evicted_for": bool(evicted and evicted["for"]),
        }
    return title


def _look_up_refusal(username: str, ahead: bool) -> str | None:
    """Why TMDB may not be asked for a title: "day" when the day's title lookups are used up,
    "query" when an open is over the query limit; None when it may."""
    at = _TITLE_DAY_LIMITER.reserve(username)
    if at is None:
        return "day"
    if ahead or _QUERY_LIMITER.check(username):
        return None
    _TITLE_DAY_LIMITER.release(username, at)
    return "query"


@router.get("/api/watch/title/{ref}")
def api_watch_title(
    ref: str, request: Request, ahead: bool = False, username: str = Depends(get_current_user)
) -> JSONResponse:
    if not REF_RE.fullmatch(ref):
        return not_found()
    if ahead and not _AHEAD_LIMITER.check(username):
        return respond_err("too_many_requests", status=429)
    conn = get_db()
    libraries = lib.scanned_library_ids(conn)
    is_admin = get_user_role(conn, username) == "admin"
    kind, _, rest = ref.partition("-")

    def admins(title: dict[str, Any] | None) -> dict[str, Any] | None:
        return _with_facts_ahead(conn, libraries, title, username) if is_admin else title

    def held(library_ref: str) -> dict[str, Any] | None:
        return admins(_held_title(request, conn, username, is_admin, libraries, library_ref))

    def without_tmdb(otherwise: JSONResponse) -> JSONResponse:
        """The library's own copy of the TMDB title asked for; *otherwise* when it has none."""
        if kind != "tmdb":
            return otherwise
        media_type, _, tmdb_id = rest.partition("-")
        for copy in seen_titles.library_refs(conn, libraries, (media_type, int(tmdb_id))):
            if (title := held(copy)) is not None:
                return respond_ok(title)
        stood_in = admins(
            _evicted_stand_in(request, conn, username, libraries, media_type, int(tmdb_id))
        )
        return otherwise if stood_in is None else respond_ok(stood_in)

    if kind in ("movie", "show"):
        title = held(ref)
        if title is None and kind == "movie" and (evicted := lib.evicted_film(conn, rest)):
            # The page follows library_ref, as it does a TMDB title the library holds.
            return respond_ok({"library_ref": evicted[0]})
        return not_found() if title is None else respond_ok(title)

    client = _tmdb_client(request, conn)
    day_used_up = False

    def may_look_up() -> bool:
        nonlocal day_used_up
        refusal = _look_up_refusal(username, ahead)
        day_used_up = refusal == "day"
        return refusal is None

    try:
        if kind != "tmdb":
            rec = _recommended(conn, username, kind, rest)
            if rec is None:
                return not_found()
            return respond_ok(_recommended_title(request, conn, username, client, ref, kind, rec))
        if client is None:
            return without_tmdb(respond_err("tmdb_not_configured", status=503))
        media_type, _, tmdb_id = rest.partition("-")
        # Any id can be asked for, so only a title TMDB must answer counts against the limits;
        # a cached one is free.
        return respond_ok(
            admins(
                _tmdb_title(
                    request,
                    conn,
                    username,
                    client,
                    ref,
                    media_type,
                    int(tmdb_id),
                    None,
                    may_look_up,
                )
            )
        )
    except disk_cache.Refused:
        if day_used_up:
            wait = _TITLE_DAY_LIMITER.retry_after(username)
            capped = respond_err("title_day_limit", status=429, retry_after=wait)
            capped.headers["Retry-After"] = str(wait)
            return without_tmdb(capped)
        return without_tmdb(respond_err("too_many_requests", status=429))
    except catalog.TmdbBusy:
        return without_tmdb(respond_err("too_many_requests", status=429))
    except catalog.TitleNotFound:
        return not_found()
    except catalog.TmdbUnavailable:
        return without_tmdb(respond_err("tmdb_request_failed", status=502))


def _evicted_stand_in(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    media_type: str,
    tmdb_id: int,
) -> dict[str, Any] | None:
    """The page of an evicted film or show from what mediaman holds of it, where TMDB gives
    none: the eviction record and the old library row. None for a title not evicted."""
    if media_type not in ("movie", "tv"):
        return None
    arr = catalog.arr_view(conn, request.app.state.config.secret_key, wait_s=ARR_WAIT_S)
    tvdb_id = arr.tvdb_id(tmdb_id) if media_type == "tv" else None
    found = [
        e
        for e in lib.evicted_titles(
            conn, libraries, tmdb_ids=[tmdb_id], tvdb_ids=[tvdb_id] if tvdb_id else []
        )
        if (e.season_number is None) == (media_type == "movie")
    ]
    if not found:
        return None
    first = found[0]
    row = conn.execute("SELECT year FROM media_items WHERE id = ?", (first.media_key,)).fetchone()
    numbers = sorted({e.season_number for e in found if e.season_number is not None})
    fields = {
        **catalog.tmdb_fields({}, media_type),
        "title": first.title,
        "year": row["year"] if row else None,
        "season_count": len(numbers) if media_type == "tv" else None,
        "poster_url": poster_url(first.media_key),
        "tmdb_seasons": [
            {"number": n, "name": f"Season {n}", "episode_count": None, "air_date": None}
            for n in numbers
        ],
        "tvdb_id": tvdb_id or first.tvdb_id,
    }
    return _title_of_fields(
        request,
        conn,
        username,
        None,
        f"tmdb-{media_type}-{tmdb_id}",
        media_type,
        tmdb_id,
        None,
        fields,
        lambda: arr,
    )


def _recommended(
    conn: sqlite3.Connection, username: str, kind: str, key: str
) -> SuggestionDetail | None:
    rec = (
        fetch_pick(conn, username, int(key))
        if kind == "pick"
        else fetch_suggestion_by_id(conn, int(key))
    )
    return rec if rec is not None and rec.media_type in ("movie", "tv") else None


def _recommended_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    client: TmdbClient | None,
    ref: str,
    kind: str,
    rec: SuggestionDetail,
) -> dict[str, Any]:
    """A recommendation (*kind* "pick" or "rec"): TMDB's title, or what was stored of it when
    TMDB has no id for it or gives no answer. Raises TitleNotFound."""
    download_url = (
        f"/api/watch/picks/{rec.id}/download"
        if kind == "pick"
        else f"/api/recommended/{rec.id}/download"
    )
    out: dict[str, Any] | None = None
    if rec.tmdb_id and client is not None:
        try:
            out = _tmdb_title(
                request, conn, username, client, ref, rec.media_type, rec.tmdb_id, download_url
            )
        except catalog.TitleNotFound:
            raise
        except catalog.TmdbUnavailable:
            pass  # What was stored is better than none.
    if out is None:
        out = _stored_title(request, conn, username, client, ref, rec, download_url)
    disliked = disliked_titles(conn, username) if kind == "pick" else []
    down = {title.casefold() for title in disliked}
    out.update(
        reason=rec.reason or None,
        why=pick_why(rec.reason, rec.because_of, own=kind == "pick", disliked=disliked),
        ai_pick=True,
        because_of=[title for title in rec.because_of if title.casefold() not in down],
    )
    return out


def _stored_title(
    request: Request,
    conn: sqlite3.Connection,
    username: str,
    client: TmdbClient | None,
    ref: str,
    rec: SuggestionDetail,
    download_url: str,
) -> dict[str, Any]:
    fields = {
        **catalog.tmdb_fields({}, rec.media_type),
        "title": rec.title,
        "year": rec.year,
        "season_count": None,
        "overview": tidy_summary(rec.description) or "",
        "poster_url": catalog.tmdb_image_url(rec.poster_url, "w500"),
        "tmdb_rating": rec.rating,
    }
    if rec.tmdb_id:
        out = _title_of_fields(
            request, conn, username, client, ref, rec.media_type, rec.tmdb_id, download_url, fields
        )
    else:
        out = _payload(ref, "movie" if rec.media_type == "movie" else "show", client is not None)
        for name in ("title", "year", "overview", "poster_url"):
            out[name] = fields[name]
        out["ratings"]["tmdb"] = rec.rating
    out["ratings"]["rt"] = out["ratings"]["rt"] or rec.rt_rating
    # The title's ratings are asked for by TMDB's words of it.
    out["ratings_pending"] = False
    return out


@router.get("/api/watch/title/{ref}/ratings")
def api_watch_title_ratings(
    ref: str, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """A title's ratings, with OMDb asked for those not held: what the title leaves to be asked
    after it, as OMDb can be slow to answer."""
    if not REF_RE.fullmatch(ref):
        return not_found()
    conn = get_db()
    client = _tmdb_client(request, conn)
    if client is None:
        return respond_err("tmdb_not_configured", status=503)
    found = _rated(request, conn, username, client, ref)
    if found is None:
        return not_found()
    media_type, tmdb_id, listed = found
    # Counted once, whatever TMDB and OMDb must be asked; what is held is free.
    allowed: list[bool] = []

    def allow_fetch() -> bool:
        if not allowed:
            allowed.append(_RATINGS_LIMITER.check(username))
        return allowed[0]

    try:
        fields = catalog.details(client, media_type, tmdb_id, allow_fetch=allow_fetch)
    except (disk_cache.Refused, catalog.TmdbBusy):
        return respond_err("too_many_requests", status=429)
    except catalog.TitleNotFound:
        return not_found()
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    ratings = _ratings(
        conn,
        request.app.state.config.secret_key,
        media_type,
        tmdb_id,
        listed.title if listed else fields["title"],
        fields["year"] or (listed.year if listed else None),
        allow_fetch,
    )
    return respond_ok({"ratings": _rating_fields(ratings, fields["tmdb_rating"])})


def _is_outside(
    request: Request, conn: sqlite3.Connection, listed: lib.LibraryMovie | lib.LibraryShow
) -> bool:
    """Whether Plex, when it answers, places a listed title outside the scanned libraries."""
    libraries = lib.scanned_library_ids(conn)
    try:
        plex = open_plex(request, conn)
        if isinstance(listed, lib.LibraryMovie):
            item = plex.get_item(listed.key)
            return item.type != "movie" or not is_in_libraries(item, libraries)
        return not is_in_libraries(plex.get_show(listed.key), libraries)
    except PlexError:
        return False


def _rated(
    request: Request, conn: sqlite3.Connection, username: str, client: TmdbClient, ref: str
) -> tuple[str, int, lib.LibraryMovie | lib.LibraryShow | None] | None:
    """The kind ("movie" or "tv") and TMDB id of the title *ref* names, and the library title
    it is when the ref is of one; None when there is no such title or TMDB id."""
    kind, _, rest = ref.partition("-")
    if kind in ("movie", "show"):
        listed = _library_title(conn, lib.scanned_library_ids(conn), ref)
        if listed is None or _is_outside(request, conn, listed):
            return None
        if isinstance(listed, lib.LibraryMovie):
            return ("movie", listed.tmdb_id, listed) if listed.tmdb_id else None
        show_id = _show_tmdb_id(request, conn, client, listed)
        return ("tv", show_id, listed) if show_id else None
    if kind == "tmdb":
        media_type, _, tmdb_id = rest.partition("-")
        return media_type, int(tmdb_id), None
    rec = _recommended(conn, username, kind, rest)
    return (rec.media_type, rec.tmdb_id, None) if rec and rec.tmdb_id else None


@router.get("/api/watch/title/{ref}/collection")
def api_watch_title_collection(
    ref: str, request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """The films of the collection that film *ref* is part of, ``here`` marking its own, and
    why one is not to be asked for; null when there is nothing to show."""
    if not REF_RE.fullmatch(ref):
        return not_found()
    nothing = JSONResponse(None)
    if ref.startswith(("show-", "tmdb-tv-")):
        return nothing
    conn = get_db()
    client = _tmdb_client(request, conn)
    found = _rated(request, conn, username, client, ref) if client is not None else None
    if client is None or found is None or found[0] != "movie":
        return nothing
    tmdb_id = found[1]
    # Counted once, though TMDB may be asked for the film and for its collection.
    allowed: list[bool] = []

    def allow_fetch() -> bool:
        if not allowed:
            allowed.append(_COLLECTION_LIMITER.check(username))
        return allowed[0]

    try:
        collection = catalog.film_collection(client, tmdb_id, allow_fetch=allow_fetch)
    except (disk_cache.Refused, catalog.TmdbBusy):
        return respond_err("too_many_requests", status=429)
    except catalog.TitleNotFound:
        return nothing
    except catalog.TmdbUnavailable:
        return respond_err("tmdb_request_failed", status=502)
    if collection is None or len(collection["films"]) < 2:
        return nothing
    films = collection["films"]
    [found_cards] = _discover_cards(request, conn, client, username, [films])
    marks = card_marks(seen_titles.person_marks(conn, username), client)
    cards = scored(conn, [marked(card, marks) for card in found_cards])
    arr = _arr(request, conn)
    radarr = "not_set_up" if "radarr" in arr.not_set_up else None
    if radarr is None and not arr.answers_for("movie"):
        radarr = "unavailable"
    shown = []
    for film, card in zip(films, cards, strict=True):
        why_not = _why_not_to_request(card, film["release_date"], radarr)
        shown.append(
            {
                **card,
                "release_date": film["release_date"],
                "here": film["id"] == tmdb_id,
                "can_request": why_not is None,
                "why_not": why_not,
            }
        )
    return JSONResponse({"name": collection["name"], "films": shown})


def _why_not_to_request(
    card: Mapping[str, object], release_date: str | None, radarr_off: str | None
) -> str | None:
    """Why the film of *card* may not be asked for, or None; *radarr_off* is why Radarr can't
    take it ("not_set_up", "unavailable"), or None."""
    state = card["download_state"]
    if card["in_library"] or state in (ACTION_IN_LIBRARY, ACTION_PARTIAL):
        return "held"
    if state is not None:
        return "requested"
    if release_date is None:
        return "undated"
    if release_date > now_utc().date().isoformat():
        return "unreleased"
    return radarr_off


@router.get("/api/watch/title/{ref}/season/{number}")
def api_watch_title_season(
    ref: str,
    number: int,
    request: Request,
    words: bool = False,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """The episodes of one season of a library show, with this person's progress. TMDB is waited
    for only when asked for its *words* too; else ``words_pending`` says that it may have some."""
    if not REF_RE.fullmatch(ref) or not ref.startswith("show-") or not 0 <= number <= 9999:
        return not_found()
    key = ref.removeprefix("show-")
    conn = get_db()
    libraries = lib.scanned_library_ids(conn)
    listed = lib.find_show(conn, libraries, key)
    if listed is None:
        return not_found()
    try:
        plex = open_plex(request, conn)
        show = plex.get_show(key)
        if not is_in_libraries(show, libraries):
            return not_found()
        season = next((s for s in show.seasons if s.index == number), None)
        if season is None:
            return not_found()
        episodes = (
            show.last_episodes
            if season is show.seasons[-1] and show.last_episodes is not None
            else plex.get_season_episodes(season.rating_key)
        )
    except PlexItemNotFound:
        return not_found()
    except PlexError as exc:
        return respond_err(plex_error_code(exc), status=503)
    # The player's Back opens the show on this season.
    origin = title_path(ref, listed.title, season=number)
    client = _tmdb_client(request, conn)
    found, pending = None, False
    if client is not None and not _is_described(season, episodes):
        tmdb_id = (
            _show_tmdb_id(request, conn, client, listed)
            if words
            else held_show_tmdb_id(conn, listed)
        )
        # Who knows a show by its TVDB id alone is yet to be asked.
        pending = tmdb_id is None and not words and bool(listed.tvdb_id)
        if tmdb_id is not None:
            try:
                found = _tmdb_season(client, tmdb_id, number, episodes, wait=words)
            except disk_cache.Refused:
                pending = not words
    # What was seen or marked during the wait counts.
    progress = seen_titles.with_covered(
        conn, username, libraries, key, show_progress(conn, username, key)
    )
    kept = kept_show_places(conn, username, listed.tvdb_id, held_show_tmdb_id(conn, listed))
    _with_kept(progress, kept, episodes, number, key)
    return respond_ok(
        {
            "key": season.rating_key,
            "watched": _season_watched(episodes, progress, None, season),
            **_season_about(season, episodes, found),
            "episode_count": len(episodes),
            "episodes": _described_rows(episodes, progress, origin, found),
            "words_pending": pending,
        }
    )


def _keep(facts: lib.TitleFacts) -> dict[str, str]:
    if facts.show_keep is not None:
        return {"state": "show_kept", "label": protection_label(*facts.show_keep) or "Kept"}
    keeps = list(facts.item_keeps.values())
    total = len(facts.item_ids)
    if keeps and len(keeps) == total:
        if all(action == "protected_forever" for action, _ in keeps):
            return {"state": "forever", "label": "Kept forever"}
        soonest = min((k for k in keeps if k[0] != "protected_forever"), key=lambda k: k[1] or "")
        return {"state": "kept", "label": protection_label(*soonest) or "Kept"}
    if keeps:
        return {"state": "none", "label": f"{len(keeps)} of {total} seasons kept"}
    return {"state": "none", "label": "Not kept"}


# Why the evictor leaves a title alone, by its copy check's reason.
_NO_COPY: dict[str | None, str] = {
    None: "no copy to download again",
    "hand_picked": "its copy was picked by hand",
    "error": "its copy could not be checked",
}


def _cleanup(
    conn: sqlite3.Connection, kind: str, key: str, facts: lib.TitleFacts, kept: bool, now: datetime
) -> dict[str, str | None]:
    """What eviction does with a library title: never with a keep, not while it is new, not
    while only what can be downloaded again is evicted and its copy check found none, else
    only when its disk needs the room."""
    if kept:
        return {"label": "Never evicted", "sub": None}
    added = parse_iso_utc(facts.added_at)
    if kind == "movie" and added is not None and now - added < ARRIVED_TODAY_FOR:
        tmdb_id = lib.film_tmdb_id(conn, key)
        again = tmdb_id is not None and lib.was_evicted_film(conn, tmdb_id)
        return {
            "label": "Stays at least a day",
            "sub": "downloaded again today" if again else "arrived today",
        }
    check = lib.last_copy_check(conn, facts.item_ids)
    checked = parse_iso_utc(check["checked_at"]) if check else None
    if (
        check is not None
        and not check["found"]
        and checked is not None
        and is_fresh(checked, now)
        and read_eviction_config(conn).evict_only_recoverable
    ):
        return {"label": "Not evicted", "sub": _NO_COPY.get(check["reason"], _NO_COPY[None])}
    return {"label": "Reclaimable", "sub": "only if its disk needs room"}


def _last_watched_by(
    conn: sqlite3.Connection,
    film_key: str,
    username: str,
    plex_last: str | None = None,
    tmdb_id: int | None = None,
) -> dict[str, Any]:
    """When the film was last watched, and where, when *username* was the one. *plex_last*
    is the library's own record, which covers watching in a Plex app. *tmdb_id* is of a film
    in the library, whose place set aside while it was away counts until the scan gives it back."""
    last = lib.last_watch_of(conn, film_key)
    place = kept_place(conn, username, film_key) if last and last[1] == username else None
    aside = set_aside_last_watch(conn, tmdb_id) if tmdb_id else None
    if aside is not None and (last is None or later(aside[0], last[0]) == aside[0]):
        last = (aside[0], aside[1])
        place = aside[2] if aside[1] == username else None
    when = last[0] if last else None
    # Who watched in a Plex app is not known: a date only Plex has is nobody's in particular.
    ours = bool(last and last[1] == username and later(when, plex_last) == when)
    return {
        "last_watched": later(when, plex_last),
        "last_watched_by_you": ours,
        "last_watched_place": int(place) if ours and place is not None else None,
    }


def _evicted_facts(conn: sqlite3.Connection, e: lib.Evicted, username: str) -> dict[str, Any]:
    """An evicted film's facts, from its eviction: no scan holds it now. When it was last
    watched says whether *username* did, and where they left it."""
    keep_free = read_eviction_config(conn).keep_free_gb
    last_watched = _last_watched_by(conn, e.media_key, username)
    return {
        "size": format_bytes(e.size_bytes) if e.size_bytes else None,
        "size_bytes": e.size_bytes,
        "added": lib.item_added_at(conn, e.media_key),
        **last_watched,
        "deletion": None,
        "deletions": [],
        "keep": None,
        "cleanup": None,
        "evicted": {
            "at": e.evicted_at,
            "for": all_titles.room_for(e.detail, keep_free, admin=True),
        },
        "actions": {"keep_wrapper": None, "delete": None},
    }


def _evicted_film(
    conn: sqlite3.Connection, libraries: list[str], tmdb_id: int | None, key: str | None = None
) -> lib.Evicted | None:
    """The film *tmdb_id*'s eviction where it is not back; given *key*, only one of that
    library key."""
    if tmdb_id is None:
        return None
    return next(
        (
            e
            for e in lib.evicted_titles(conn, libraries, tmdb_ids=[tmdb_id])
            if e.season_number is None
            and e.tmdb_id == tmdb_id
            and (key is None or e.media_key == key)
        ),
        None,
    )


@router.get("/api/watch/admin/title/{ref}")
def api_watch_admin_title(ref: str, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """Size, dates, keeps and cleanup of a library title, and what its Keep and Delete
    controls act on; of a film evicted, its size then and what the room went to."""
    if not REF_RE.fullmatch(ref):
        return not_found()
    conn = get_db()
    facts = _admin_facts(conn, lib.scanned_library_ids(conn), ref, admin)
    return not_found() if facts is None else respond_ok(facts)


def _admin_facts(
    conn: sqlite3.Connection, libraries: list[str], ref: str, admin: str
) -> dict[str, Any] | None:
    """The facts of the library or evicted title *ref* as *admin* is shown them; None for
    a title that has none."""
    if ref.startswith("tmdb-movie-"):
        gone = _evicted_film(conn, libraries, int(ref.removeprefix("tmdb-movie-")))
        return _evicted_facts(conn, gone, admin) if gone else None
    if not ref.startswith(("movie-", "show-")):
        return None
    kind, _, key = ref.partition("-")
    if kind == "movie" and (
        gone := _evicted_film(conn, libraries, lib.film_tmdb_id(conn, key), key)
    ):
        return _evicted_facts(conn, gone, admin)
    now = now_utc()
    # Read before what the page shows, so a keep made between the two is never taken for the one shown.
    read = fetch_keep(conn, key) if kind == "movie" else None
    facts = lib.title_facts(conn, libraries, kind, key, now)
    if facts is None:
        return None
    keep = _keep(facts)
    is_show = kind == "show"
    delete: dict[str, Any] | None
    if keep["state"] != "none":
        delete = None
    elif is_show:
        delete = {"kind": "seasons", "show_rk": key, "title": facts.title}
    else:
        delete = {"kind": "movie", "id": key, "title": facts.title}
    return {
        "size": format_bytes(facts.size_bytes),
        "size_bytes": facts.size_bytes,
        "added": facts.added_at,
        **(
            _last_watched_by(conn, key, admin, facts.last_watched_at, lib.film_tmdb_id(conn, key))
            if kind == "movie"
            else {"last_watched": facts.last_watched_at}
        ),
        # Nothing is deleted on a date any more.
        "deletion": None,
        "deletions": [],
        "keep": keep,
        "cleanup": _cleanup(conn, kind, key, facts, keep["state"] != "none", now),
        "evicted": None,
        "actions": {
            "keep_wrapper": {
                "id": facts.item_ids[0],
                "is_tv": is_show,
                "show_rk": key if is_show else "",
                "has_rk": is_show,
                "show_title": facts.title,
                "keep": asdict(read) if read else None,
                "seasons": len(facts.item_ids) if is_show else None,
                "has_keeps": facts.show_keep is not None or bool(facts.item_keeps),
            },
            "delete": delete,
        },
    }


__all__ = ["REF_RE", "router"]
