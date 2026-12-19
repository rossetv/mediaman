"""Downloads: unified NZBGet + Radarr/Sonarr queue. Merging, matching and state mapping
live under mediaman.domain; the routes only authenticate and hand the result over as JSON.
The /downloads address leads to Downloading on Watch.
"""

from __future__ import annotations

import copy
import logging
import sqlite3
import threading
import time
from typing import Annotated, Any, cast

import requests
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.responses import Response

from mediaman.domain.acquisition import answer_within
from mediaman.domain.acquisition.build import build_nzbget_from_db
from mediaman.domain.acquisition.fetcher._base import is_film_id
from mediaman.domain.acquisition.import_retry import try_again
from mediaman.domain.auth.middleware import (
    get_current_admin,
    get_current_user,
    resolve_page_session,
)
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import coming_up, requested, strip
from mediaman.domain.downloads.abandon import abandon_movie, abandon_seasons, abandon_series
from mediaman.domain.downloads.nzbget import NzbgetError
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    build_downloads_response,
    downloads_subtitle,
)
from mediaman.domain.downloads.queue.items import DownloadsResponse
from mediaman.domain.library import catalog
from mediaman.domain.library.catalog import tmdb_image_url
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.shared.title_path import title_path
from mediaman.web.middleware.rate_limit import rate_limit
from mediaman.web.responses import respond_failure
from mediaman.web.routes.download import drop_arr_cache
from mediaman.web.routes.downloads_strip import (
    STRIP_DRAWN_WIDTH,
    coming_of,
    current,
    held_poster,
    in_library,
    is_tmdb_id,
    kind_of,
    known_year,
    library_of,
    library_title,
    mark_playable,
    sized_poster,
    small_poster,
    title_ref,
    tmdb_id_of,
    with_retrying,
)
from mediaman.web.routes.poster.title_art import title_art
from mediaman.web.routes.watch.card_marks import scored
from mediaman.web.routes.watch.pages import watch_shell

logger = logging.getLogger(__name__)

router = APIRouter()


# One bucket per admin across abandon, resume and try-again, which each call Radarr, Sonarr or NZBGet.
_ITEM_ACTION_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=300, key="actor")


class AbandonRequest(BaseModel):
    seasons: list[int] = Field(default_factory=list)
    arr_id: int | None = None


class ItemRequest(BaseModel):
    arr_id: int | None = None


def _ring(
    conn: sqlite3.Connection,
    data: DownloadsResponse,
    asked_at: float,
    index: catalog.LibraryIndex,
    username: str,
    *,
    admin: bool,
) -> dict[str, object] | None:
    """What /api/downloads/strip says to *username* of what is downloading, its items left out,
    of what was just read: nobody is asked for it."""

    def make(before: strip.Strip) -> strip.Strip:
        items = mark_playable(conn, strip.collect(data, before.items, now_utc()), index)
        upcoming = data["upcoming"]
        return strip.Strip(tuple(items), data["outage"], len(upcoming), coming_of(upcoming))

    answer = strip.on_page.offer(make, asked_at)
    if answer is None:
        return None
    own = None if admin else requested.mine(conn, username, answer.strip.items)
    soon = None if admin else requested.coming_mine(conn, username, answer.strip.coming)
    return {**strip.payload(answer, admin=admin, only=own, soon=soon), "items": []}


def _in_library(
    conn: sqlite3.Connection,
    item: dict[str, object],
    index: catalog.LibraryIndex,
    arr: catalog.ArrView | None,
) -> bool:
    """Whether the title of a recent download is there to play."""
    done = parse_iso_utc(str(item.get("completed_at") or "")) or now_utc()
    return in_library(conn, index, kind_of(item), tmdb_id_of(item), str(item["title"]), done, arr)


def _poster(item: dict[str, object], index: catalog.LibraryIndex) -> str:
    """Its poster at mediaman's own address, at the size the strip asks for it: TMDB's, the one
    TMDB told of its title before, or the library's; "" when the app knows none."""
    poster = tmdb_image_url(item.get("poster_url") or "", "w342")
    if not poster:
        tmdb_id, kind = tmdb_id_of(item), kind_of(item)
        known = held_poster(kind, tmdb_id) if tmdb_id else ""
        ref = None if known else library_title(index, kind, tmdb_id, str(item["title"]))
        poster = known or (title_art(ref.partition("-")[2])["poster_url"] if ref else "")
    return sized_poster(poster, STRIP_DRAWN_WIDTH)


def _scores(
    conn: sqlite3.Connection, items: list[dict[str, object]], arr: catalog.ArrView
) -> dict[tuple[str, int], dict[str, object]]:
    """What critics scored each of *items* that has a TMDB id, by its kind and id, as the ratings
    cache holds it: {"rt", "imdb"}, either None where only the other is held. Each is noted by
    its title and year, where *arr* or TMDB told that, for the background job to ask OMDb of."""
    cards: list[dict[str, Any]] = []
    for item in items:
        tmdb_id, kind = tmdb_id_of(item), kind_of(item)
        if tmdb_id is None or not is_tmdb_id(tmdb_id):
            continue
        cards.append(
            {
                "tmdb_ref": f"tmdb-{kind}-{tmdb_id}",
                "key": (kind, tmdb_id),
                "title": str(item["title"]),
                "year": known_year(kind, tmdb_id, arr),
            }
        )
    scored(conn, cards)
    return {
        card["key"]: {"rt": card.get("rt"), "imdb": card.get("imdb")}
        for card in cards
        if "rt" in card or "imdb" in card
    }


_BUILT_LOCK = threading.Lock()
# How long the built queue is reused: as long as the shared answer of /api/downloads/strip.
_BUILT_HOLD_S = strip.HOLD_S


def _built(request: Request, conn: sqlite3.Connection, secret_key: str) -> DownloadsResponse:
    """The queue as built within the last few seconds, for every caller of the app, else built
    anew: each build asks Radarr, Sonarr and NZBGet. A copy, as the callers reshape it. A build
    that began before an item was acted on is answered to its own caller and not held."""
    started = time.monotonic()
    with _BUILT_LOCK:
        held = getattr(request.app.state, "downloads_built", None)
        generation = getattr(request.app.state, "downloads_built_generation", 0)
    if held is None or started - held[0] >= _BUILT_HOLD_S:
        held = (started, build_downloads_response(conn, secret_key))
        with _BUILT_LOCK:
            if getattr(request.app.state, "downloads_built_generation", 0) == generation:
                request.app.state.downloads_built = held
    return copy.deepcopy(held[1])


def _forget_built(request: Request) -> None:
    """Drop the held queue, as what was just done to an item has changed it, and any build
    still under way."""
    with _BUILT_LOCK:
        request.app.state.downloads_built = None
        request.app.state.downloads_built_generation = (
            getattr(request.app.state, "downloads_built_generation", 0) + 1
        )


# rationale: which items an admin had tried again, by retry key and when; kept in the process,
# as a restart only puts off saying so. Guarded by _RETRY_LOCK.
_RETRY_PENDING: dict[str, float] = {}
_RETRY_LOCK = threading.Lock()
# A build that began before the click may still show the item stopped.
_RETRY_GRACE_S = 60.0


def _mark_retry_pending(items: list[dict[str, object]], *, complete: bool) -> None:
    """Say on each item whether an admin has had it tried again and it has not yet changed: it
    is still stuck and mediaman has not stopped on it again. Once it has, or is out of the
    queue, it is no longer waited for."""
    now = time.monotonic()
    with _RETRY_LOCK:
        waiting: set[str] = set()
        for item in items:
            key = item.get("retry_key")
            since = _RETRY_PENDING.get(key) if isinstance(key, str) else None
            fresh = since is not None and now - since < _RETRY_GRACE_S
            pending = since is not None and item.get("state") == "needs_attention"
            pending = pending and (fresh or not item.get("stopped"))
            item["retry_pending"] = pending
            if pending and isinstance(key, str):
                waiting.add(key)
        if complete:
            for key in [k for k in _RETRY_PENDING if k not in waiting]:
                del _RETRY_PENDING[key]


def _is_coming_soon(conn: sqlite3.Connection, secret_key: str, refs: list[str]) -> bool:
    """Whether any title coming soon is one of *refs*, as the shared answer of
    /api/downloads/strip has them: nobody is asked for it past its time."""
    try:
        coming = current(conn, secret_key).strip.coming
    except strip.Unavailable:
        return False
    if not coming:
        return False
    index = library_of(conn, secret_key)
    for kind, tmdb_id in coming:
        held = (index.movies_by_tmdb if kind == "movie" else index.shows_by_tmdb).get(tmdb_id)
        if f"tmdb-{kind}-{tmdb_id}" in refs or (held and held in refs):
            return True
    return False


def _page_payload(
    conn: sqlite3.Connection,
    secret_key: str,
    username: str,
    built: DownloadsResponse,
    *,
    admin: bool,
) -> tuple[DownloadsResponse, dict[str, object] | None]:
    """The downloads with posters at mediaman's own address, so a browser here never calls
    TMDB or another service, and films of one title by their labels; and what the header's
    ring is told of them. A recent download the library does not hold yet was only added. A
    viewer is told of a service that does not answer only that downloads are not available.
    One that needs attention says whether mediaman will look for another copy; the key that is
    read by is the server's alone. Copies: completion detection keeps the items as they came.
    """
    asked_at = strip.on_page.now()
    data = with_retrying(conn, built)
    index = library_of(conn, secret_key)
    _mark_retry_pending(
        [*([data["hero"]] if data["hero"] else []), *data["queue"]], complete=not data["outage"]
    )
    every = [*([data["hero"]] if data["hero"] else []), *data["queue"], *data["upcoming"]]
    every += data["recent"]
    # The row's own view, as it was last read: the page's poll asks Radarr and Sonarr no more.
    held = catalog.held_arr_view()
    scores = _scores(conn, every, held)

    def shown(item: dict[str, object]) -> dict[str, object]:
        title = item.get("label") or item["title"]
        tmdb_id = tmdb_id_of(item)
        poster = _poster(item, index)
        page_item = {
            **item,
            "title": title,
            "poster_url": poster,
            "small_poster_url": small_poster(poster),
            "title_ref": title_ref(index, held, kind_of(item), tmdb_id, str(item["title"])),
            "scores": scores.get((kind_of(item), tmdb_id)) if tmdb_id else None,
        }
        page_item.pop("retry_key", None)
        page_item.pop("attention_reasons", None)
        return page_item

    page: DownloadsResponse = {
        **data,
        "hero": shown(data["hero"]) if data["hero"] else None,
        "queue": [shown(item) for item in data["queue"]],
        "upcoming": [shown(item) for item in data["upcoming"]],
        "recent": [shown(item) for item in data["recent"]],
    }
    # Radarr's years are asked for only when a film is among them.
    films = any(kind_of(item) == "movie" for item in page["recent"])
    with answer_within():
        arr = catalog.arr_view(conn, secret_key) if films else None
    for item in page["recent"]:
        if not _in_library(conn, item, index, arr):
            item["readiness"] = "unknown"
    if not admin and data["outage"]:
        page["outage"], page["unreachable"], page["refused"] = VIEWER_OUTAGE, [], []
    return page, _ring(conn, data, asked_at, index, username, admin=admin)


def _former_id(item: dict[str, object]) -> str | None:
    dl_id, title = str(item["id"]), str(item["title"])
    return f"radarr:{title}" if is_film_id(dl_id, title) else None


def _is_shown_as(item: dict[str, object], dl_id: str) -> bool:
    """Whether *item* is the title a page showed as *dl_id*: a film by its TMDB id, which stays
    with it when it is renamed, and anything else by its id. Radarr and Sonarr hand a number
    out again once reinstalled, so that alone does not tell."""
    item_id = str(item["id"])
    _, has_number, tmdb_id = dl_id.rpartition("#")
    if dl_id.startswith("radarr:") and has_number and tmdb_id.isdecimal():
        return is_film_id(item_id, str(item["title"])) and item_id.endswith(f"#{tmdb_id}")
    return item_id == dl_id


def _lookup_dl_item(
    conn: sqlite3.Connection, secret_key: str, dl_id: str, arr_id: int | None = None
) -> dict[str, object] | None:
    """Find the queue item a page showed as *dl_id* in a freshly built response, never trusting
    stale client-side state: with *arr_id*, the one of that number that is still the same title.
    Without an arr_id it is the one with the dl_id, which of a film may be the one it had when
    films had none of their own. Raises 409 when that is more than one title, and 503 when none
    is while a service is unreachable.
    """
    payload = build_downloads_response(conn, secret_key, steady=False)
    items = [*payload.get("queue", []), *payload.get("upcoming", [])]
    if hero := payload.get("hero"):
        items.append(hero)
    if arr_id:
        found = [i for i in items if i.get("arr_id") == arr_id and _is_shown_as(i, dl_id)]
    else:
        found = [i for i in items if dl_id in (i["id"], _former_id(i))]
    if len({item.get("arr_id") for item in found}) > 1:
        raise HTTPException(
            status_code=409,
            detail="More than one title has this name. Reload the page and try again.",
        )
    if found:
        return found[0]
    if (outage := payload.get("outage")) and payload.get("refused"):
        raise HTTPException(status_code=503, detail=f"{outage}. Check its details in Settings.")
    if outage:
        raise HTTPException(status_code=503, detail=f"{outage} right now. Try again later.")
    return None


def _own_only(payload: DownloadsResponse) -> None:
    """Leave only the downloads the viewer asked for, as _mark_askers marked them, and say how
    many in the words of downloads_subtitle, with no word of which service is down."""
    hero = payload["hero"]
    payload["hero"] = hero if hero and hero.get("mine") is True else None
    payload["queue"] = [item for item in payload["queue"] if item.get("mine") is True]
    payload["upcoming"] = [item for item in payload["upcoming"] if item.get("mine") is True]
    # Who has had what lately is nobody else's business, and nothing a viewer reads uses it.
    payload["recent"] = []
    rows = (1 if payload["hero"] else 0) + len(payload["queue"])
    coming = len(payload["upcoming"])
    if not payload["outage"]:
        payload["subtitle"] = downloads_subtitle(rows, coming)
        return
    soon = f"{coming} coming soon" if coming else ""
    payload["subtitle"] = (
        f"{downloads_subtitle(rows, coming)} · some may be missing" if rows else soon
    )


def _for_viewer(payload: DownloadsResponse) -> None:
    """Clear what only an admin uses on every item: Abandon, where Radarr and Sonarr are and
    what they say is wrong, the names of releases, and the ids and dates kept for the server's
    own bookkeeping."""
    hero = payload["hero"]
    items = [*payload["queue"], *payload["upcoming"]]
    if hero is not None:
        items.append(hero)
    cast(dict[str, object], payload).pop("downloads_set_up", None)
    for item in items:
        item.update(
            abandon_visible=False,
            arr_link="",
            arr_source="",
            arr_id=0,
            attention="",
            attention_hint="",
        )
        item.pop("tmdb_id", None)
        item.pop("paused_ids", None)
        item.pop("queued_since", None)
        item.pop("searching_since", None)
    for item in [*items, *payload["recent"]]:
        item.update(strip.for_viewer(item))


@router.get("/downloads")
def downloads_page(request: Request) -> Response:
    """The Watch page with Downloading open."""
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    return watch_shell(request, username, conn, dl_open=True)


@router.get("/api/downloads")
def downloads_api(
    request: Request,
    username: str = Depends(get_current_user),
    soon: Annotated[list[str] | None, Query()] = None,
) -> JSONResponse:
    """Everybody's downloads for an admin, a viewer's own for them. With *soon*, the refs a
    title is known by, only whether it is coming soon: of anybody's, as a title's page says it,
    with nothing of who asked or how far along it is."""
    conn = get_db()
    config = request.app.state.config
    if soon:
        return JSONResponse({"soon": _is_coming_soon(conn, config.secret_key, soon)})
    is_admin = get_user_role(conn, username) == "admin"
    built = _built(request, conn, config.secret_key)
    data, ring = _page_payload(conn, config.secret_key, username, built, admin=is_admin)
    _mark_askers(data, requested.askers(conn), username, admin=is_admin)
    if not is_admin:
        data.pop("rate", None)
        _own_only(data)
        _for_viewer(data)
    return JSONResponse({**data, "strip": ring})


def _mark_askers(
    data: DownloadsResponse,
    asked: dict[tuple[str, int], list[str]],
    username: str,
    *,
    admin: bool,
) -> None:
    """Mark each download *username* asked for as theirs; an admin is told who else asked."""
    hero = [data["hero"]] if data["hero"] else []
    for item in [*hero, *data["queue"], *data["upcoming"]]:
        tmdb_id = tmdb_id_of(item)
        names = asked.get((kind_of(item), tmdb_id), []) if tmdb_id else []
        item["mine"] = username in names
        if admin:
            item["asked_by"] = [name for name in names if name != username]


_WAITING_STATES = frozenset({"queued", "finding_copy", "searching", "stuck"})
# CSS px of a poster in the Coming up list, the only place it is drawn.
_COMING_DRAWN_WIDTH = 30


def _waiting_titles(conn: sqlite3.Connection, secret_key: str) -> set[tuple[str, int]]:
    """The titles listed as waiting to download, which Coming up does not repeat: as the shared
    answer of /api/downloads/strip has them, which the services are asked for only when it is
    past its time."""
    try:
        items = current(conn, secret_key).strip.items
    except strip.Unavailable:
        return set()
    return {
        ("movie" if item.kind == "movie" else "tv", item.tmdb_id)
        for item in items
        if item.state in _WAITING_STATES and item.tmdb_id
    }


@router.get("/api/downloads/coming-up")
@answer_within()
def downloads_coming_up(
    request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """What Radarr and Sonarr expect out soon, soonest first: an admin is told of all of it and
    who asked, a viewer only of what they asked for."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    admin = get_user_role(conn, username) == "admin"
    asked = requested.askers(conn)
    index = library_of(conn, secret_key)
    held = catalog.held_arr_view()
    items: list[dict[str, object]] = []
    waiting = _waiting_titles(conn, secret_key)
    for coming in coming_up.soon(conn, secret_key, today=now_utc().date()):
        if (coming.kind, coming.tmdb_id) in waiting:
            continue
        names = asked.get((coming.kind, coming.tmdb_id), [])
        mine = username in names
        if not admin and not mine:
            continue
        ref = title_ref(index, held, coming.kind, coming.tmdb_id, coming.title)
        year = known_year(coming.kind, coming.tmdb_id, held)
        item: dict[str, object] = {
            "title": coming.title,
            "kind": coming.kind,
            "date": coming.date,
            "season": coming.season,
            "episode": coming.episode,
            "poster_url": sized_poster(
                tmdb_image_url(coming.poster, "w342")
                or held_poster(coming.kind, coming.tmdb_id)
                or (
                    title_art(ref.partition("-")[2])["poster_url"]
                    if ref and catalog.library_href(ref)
                    else ""
                ),
                _COMING_DRAWN_WIDTH,
            ),
            "href": title_path(ref, coming.title, year=year) if ref else None,
            "mine": mine,
        }
        if admin:
            item["asked_by"] = [name for name in names if name != username]
        items.append(item)
    return JSONResponse({"items": items})


@router.post("/api/downloads/{dl_id:path}/abandon")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_abandon(
    request: Request,
    body: AbandonRequest,
    dl_id: str = Path(..., description="dl_id of the item to abandon"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Unmonitor a stuck searching item and clear its throttle row. A page sends the arr_id of
    the item it showed; one opened before it did sends none.

    Movies ignore seasons; a series needs at least one season number. Returns 404 if the
    item is no longer in the queue (another tab abandoned it, or Radarr just grabbed a
    release), 409 if it names more than one title or no longer offers Abandon (it started
    downloading, or has not searched long enough) and 400 for a malformed request (empty
    seasons on a series).
    """
    try:
        return _abandon(request, body, dl_id)
    except HTTPException as exc:
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)


def _abandon(request: Request, body: AbandonRequest, dl_id: str) -> JSONResponse:
    conn = get_db()
    secret_key = request.app.state.config.secret_key

    item = _lookup_dl_item(conn, secret_key, dl_id, body.arr_id)
    if item is None:
        raise HTTPException(status_code=404, detail="It’s no longer in the queue.")

    # What it is known by now, which a page that sent its arr_id may not have had.
    dl_id = str(item.get("id") or dl_id)
    arr_id_raw = item.get("arr_id")
    arr_id: int = int(arr_id_raw) if isinstance(arr_id_raw, int) else 0
    if arr_id == 0:
        raise HTTPException(status_code=400, detail="Radarr and Sonarr don’t track it.")
    # A confirm left open while it started downloading must not unmonitor it.
    if item.get("state") != "upcoming" and not item.get("abandon_visible"):
        raise HTTPException(
            status_code=409, detail="It’s no longer stuck searching. Reload and try again."
        )

    if item.get("kind") == "movie":
        result = abandon_movie(conn, secret_key, arr_id=arr_id, dl_id=dl_id)
    elif item.get("state") == "upcoming":
        # "Coming soon" series have no stuck-season rows; the user wants to
        # stop tracking the whole show, so unmonitor every monitored season.
        result = abandon_series(conn, secret_key, series_id=arr_id, dl_id=dl_id)
    else:
        if not body.seasons:
            raise HTTPException(status_code=400, detail="Choose at least one season.")
        result = abandon_seasons(
            conn,
            secret_key,
            series_id=arr_id,
            season_numbers=body.seasons,
            dl_id=dl_id,
        )

    # The emailed page must not offer again what was just unmonitored; a failed abandon may
    # have changed the Arr too.
    drop_arr_cache()
    _forget_built(request)
    abandoned = {"kind": result.kind, "succeeded": result.succeeded, "failed": result.failed}
    if result.failed:
        service = "Radarr" if result.kind == "movie" else "Sonarr"
        done = "stop tracking" if item.get("state") == "upcoming" else "abandon"
        words = f"{service} didn’t {done} it. Try again."
        return respond_failure(words, status=502, abandoned=abandoned)
    return JSONResponse({"ok": True, "abandoned": abandoned})


@router.post("/api/downloads/{dl_id:path}/resume")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_resume(
    request: Request,
    body: ItemRequest,
    dl_id: str = Path(..., description="dl_id of the item to resume"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Resume the downloads of one item NZBGet holds paused by themselves, as the queue now
    lists them; never NZBGet's whole queue. 404 when it is no longer listed, 409 when it is not
    paused by itself (or all of NZBGet is), 502 when NZBGet does not take it."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    try:
        item = _lookup_dl_item(conn, secret_key, dl_id, body.arr_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        ids = item.get("paused_ids")
        if item.get("state") != "paused" or not isinstance(ids, list) or not ids:
            raise HTTPException(status_code=409, detail="It’s not paused by itself. Reload.")
        client = build_nzbget_from_db(conn, secret_key)
        if client is None:
            raise HTTPException(status_code=409, detail="NZBGet isn’t set up.")
        try:
            client.resume_groups([int(i) for i in ids])
        except (SafeHTTPError, requests.RequestException, NzbgetError) as exc:
            raise HTTPException(
                status_code=502, detail="NZBGet didn’t resume it. Try again."
            ) from exc
    except HTTPException as exc:
        # NZBGet may have taken it before it failed to say so.
        _forget_built(request)
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    _forget_built(request)
    logger.info("downloads.resumed dl_id=%s nzb_ids=%s by=%s", dl_id, ids, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/try-again")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_try_again(
    request: Request,
    body: ItemRequest,
    dl_id: str = Path(..., description="dl_id of the item to try again"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Have mediaman replace an item's stuck download again, as it stopped doing when the same
    fault kept coming back. 404 when it is no longer listed, 409 when mediaman had not stopped."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    try:
        item = _lookup_dl_item(conn, secret_key, dl_id, body.arr_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        key = item.get("retry_key")
        if not isinstance(key, str) or not key or not try_again(conn, key):
            raise HTTPException(status_code=409, detail="mediaman is still trying it.")
    except HTTPException as exc:
        _forget_built(request)
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    with _RETRY_LOCK:
        _RETRY_PENDING[key] = time.monotonic()
    _forget_built(request)
    logger.info("downloads.try_again key=%s by=%s", key, admin)
    return JSONResponse({"ok": True})
