"""Read services over the title catalogue: TMDB search, the discover shelves, one title's
detail card and what the library holds as Watch shows it.

Each function takes an open connection, the app config and the person asking, and raises
BrowseError for a refusal, so the web routes and other callers answer from the same logic.
Results carry only what a viewer sees: no Plex address or token, no stream address and no
setting values.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal
from typing import cast as _cast

from mediaman.config import Config
from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition.state import annotate_download_states
from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.library import catalog as watch_catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository import watch_library as lib
from mediaman.web.routes.search import _enrichment, detail

logger = logging.getLogger(__name__)


LIBRARY_PAGE_SIZE = 40
_SEARCH_CAP = 40
_SHELF_CAP = 21
_MIN_QUERY_LEN = 2

BrowseCode = Literal[
    "too_many_requests",
    "tmdb_not_configured",
    "tmdb_request_failed",
    "not_found",
    "bad_kind",
    "bad_request",
]


class BrowseError(Exception):
    """A lookup that cannot be answered: *code* says why, *message* is shown where given."""

    def __init__(self, code: BrowseCode, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code: BrowseCode = code
        self.message = message


def _admit(user: str, throttled_log: str | None = None) -> None:
    """Spend one of *user*'s TMDB-backed lookups, or refuse."""
    limiter = _enrichment._QUERY_LIMITER
    if not limiter.check(user):
        if throttled_log:
            logger.warning("%s user=%s", throttled_log, _sanitise_log_field(user))
        raise BrowseError("too_many_requests", refusal(limiter, user))


def _client(conn: sqlite3.Connection, config: Config) -> TmdbClient:
    client = TmdbClient.from_db(
        conn, config.secret_key, timeout=_enrichment._TMDB_TIMEOUT_S, retry=False
    )
    if client is None:
        raise BrowseError("tmdb_not_configured")
    return client


def _shelf(raw: Iterable[dict[str, object]], limit: int) -> list[dict[str, object]]:
    """Normalise raw TMDB items and cap the result at limit. The slice applies after filtering
    out unusable items, so the cap counts usable results, not raw API entries.
    """
    normalised = (_enrichment._normalise_tmdb_item(tmdb_item) for tmdb_item in raw)
    rows = [item for item in normalised if item is not None][:limit]
    for row in rows:
        row["kind"] = row["media_type"]
    return rows


def _decorate(rows: list[dict[str, object]], conn: sqlite3.Connection, config: Config) -> None:
    """Stamp each row's download state ("in library", "requested", "downloading") and ratings."""
    if arr_or_engine.engine_on():
        _engine_states(rows)
    else:
        annotate_download_states(rows, conn, config.secret_key)
    _enrichment.stamp_omdb_ratings(rows, conn, config.secret_key)


def _engine_states(rows: list[dict[str, object]]) -> None:
    """``annotate_download_states`` by the engine; no state while it is starting."""
    view = watch_catalog.held_arr_view()
    view.prime((str(r["media_type"]), t) for r in rows if isinstance(t := r.get("tmdb_id"), int))
    for r in rows:
        tmdb_id = r.get("tmdb_id")
        if tmdb_id and isinstance(tmdb_id, int):
            state, pct = view.state(str(r["media_type"]), tmdb_id)
            r["download_state"] = state
            if pct is not None:
                r["download_pct"] = pct


def search(
    conn: sqlite3.Connection,
    config: Config,
    q: str,
    *,
    user: str,
    page: int | None = None,
) -> list[dict[str, object]]:
    """TMDB movies and shows matching *q*, with download state and OMDb ratings. Without
    *page*, TMDB's pages 1 and 2 are read together for up to 40 rows; with it, that one page.
    """
    if page is not None and page < 1:
        raise BrowseError("bad_request", "page must be 1 or more")
    _admit(user, "search.query_throttled")
    if len(q) < _MIN_QUERY_LEN:
        return []
    q = q[: _enrichment._MAX_QUERY_LEN]
    client = _client(conn, config)
    pages = (1, 2) if page is None else (page,)
    try:
        with (
            watch_catalog.gate.asking(client.token),
            ThreadPoolExecutor(max_workers=len(pages)) as pool,
        ):
            futures = [pool.submit(client.search_multi_paged, q, n) for n in pages]
            fetched = [future.result() for future in futures]
    except watch_catalog.TmdbBusy:
        raise BrowseError("too_many_requests") from None
    except watch_catalog.TmdbUnavailable:
        raise BrowseError("tmdb_request_failed") from None
    if not any(fetched):
        raise BrowseError("tmdb_request_failed")

    rows = _shelf([item for one_page in fetched for item in one_page], _SEARCH_CAP)
    _decorate(rows, conn, config)
    return rows


def discover(conn: sqlite3.Connection, config: Config, *, user: str) -> dict[str, Any]:
    """Trending and popular movie and TV shelves of up to 21 rows each, fetched in parallel
    and cached per shelf, with download state and OMDb ratings.
    """
    _admit(user, "search.discover_throttled")
    client = _client(conn, config)
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(watch_catalog.gate.asking(client.token))
            may_ask = True
        except watch_catalog.TmdbUnavailable:
            may_ask = False
        shelves = (
            ("trending", client.trending, None),
            ("popular_movies", client.popular_movies, "movie"),
            ("popular_tv", client.popular_tv, "tv"),
        )
        with ThreadPoolExecutor(max_workers=6) as pool:
            pages = [
                [
                    pool.submit(_enrichment._fetch_discover_shelf, key, fetch, media, n, may_ask)
                    for n in (1, 2)
                ]
                for key, fetch, media in shelves
            ]
            trending_raw, movies_raw, tv_raw = (
                [item for one_page in shelf for item in one_page.result()] for shelf in pages
            )

    trending = _shelf(trending_raw, _SHELF_CAP)
    popular_movies = _shelf(movies_raw, _SHELF_CAP)
    popular_tv = _shelf(tv_raw, _SHELF_CAP)
    _decorate(trending + popular_movies + popular_tv, conn, config)
    return {"trending": trending, "popular_movies": popular_movies, "popular_tv": popular_tv}


def title_detail(
    conn: sqlite3.Connection,
    config: Config,
    kind: str,
    tmdb_id: int,
    *,
    user: str,
) -> dict[str, object]:
    """The detail card of one TMDB movie ("movie") or series ("tv"): cast, trailer, ratings,
    download state and, for a series, its seasons.
    """
    if kind not in ("movie", "tv"):
        raise BrowseError("bad_kind", "media_type must be 'movie' or 'tv'")
    _admit(user)
    client = _client(conn, config)
    try:
        with watch_catalog.gate.asking(client.token):
            raw_data = client.details(kind, tmdb_id)
    except watch_catalog.TmdbBusy:
        raise BrowseError("too_many_requests", "TMDB is busy. Try again in a minute.") from None
    except watch_catalog.TmdbUnavailable:
        raw_data = None
    if raw_data is None:
        raise BrowseError("tmdb_request_failed")
    # TmdbClient.details types the payload generically; detail reads each field defensively.
    data = _cast(dict[str, Any], raw_data)
    if data.get("adult"):
        raise BrowseError("not_found")
    card: dict[str, object] = detail.build_card(conn, config.secret_key, kind, tmdb_id, data)
    card["kind"] = kind
    return card


def _library_row(title: lib.LibraryMovie | lib.LibraryShow, watched: set[str]) -> dict[str, object]:
    kind = "movie" if isinstance(title, lib.LibraryMovie) else "show"
    return {
        "kind": kind,
        "tmdb_id": title.tmdb_id,
        "title": title.title,
        "year": title.year,
        "library_item": title.key,
        "poster_url": f"/api/poster/{title.key}",
        "watched": f"{kind}-{title.key}" in watched,
        **({"season_count": title.season_count} if isinstance(title, lib.LibraryShow) else {}),
    }


def watch_library(
    conn: sqlite3.Connection,
    config: Config,
    *,
    user: str,
    q: str | None = None,
    kind: str | None = None,
    page: int = 1,
) -> dict[str, object]:
    """The titles in the scanned libraries as any viewer browses them on Watch: those whose
    names match *q* best first, else the newest added. *kind* narrows to "movie" or "show".
    Each row's ``library_item`` is the library's own id for the title. ``total`` counts every
    match; a page holds 40 rows.
    """
    del config
    if kind not in (None, "movie", "show"):
        raise BrowseError("bad_kind", "kind must be 'movie' or 'show'")
    if page < 1:
        raise BrowseError("bad_request", "page must be 1 or more")
    libraries = lib.scanned_library_ids(conn)
    term = (q or "").strip()[: _enrichment._MAX_QUERY_LEN]
    if term:
        found, _ = lib.search_library(conn, libraries, term, 10**9)
    else:
        found = lib.newest_first(
            [*lib.library_movies(conn, libraries), *lib.library_shows(conn, libraries)]
        )
    if kind is not None:
        want = lib.LibraryMovie if kind == "movie" else lib.LibraryShow
        found = [title for title in found if isinstance(title, want)]
    start = (page - 1) * LIBRARY_PAGE_SIZE
    shown = found[start : start + LIBRARY_PAGE_SIZE]
    watched = lib.seen_refs(conn, user, libraries) if shown else set()
    return {
        "items": [_library_row(title, watched) for title in shown],
        "total": len(found),
        "page": page,
    }
