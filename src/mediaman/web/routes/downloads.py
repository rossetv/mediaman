"""Downloads: the engine's download queue. The routes only authenticate and hand the result
over as JSON. The /downloads address leads to Downloading on Watch.
"""

from __future__ import annotations

import copy
import logging
import sqlite3
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import (
    get_current_admin,
    get_current_user,
    resolve_page_session,
)
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import requested, strip
from mediaman.domain.downloads.queue import (
    VIEWER_OUTAGE,
    DownloadsResponse,
    build_downloads_response,
)
from mediaman.domain.library import catalog
from mediaman.domain.library.catalog import tmdb_image_url
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.media_actions import jobs
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.shared.title_path import title_path
from mediaman.web.middleware.rate_limit import rate_limit
from mediaman.web.responses import respond_failure
from mediaman.web.routes.downloads_strip import (
    STRIP_DRAWN_WIDTH,
    coming_of,
    current,
    held_poster,
    held_ref,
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
)
from mediaman.web.routes.poster.title_art import title_art
from mediaman.web.routes.watch.card_marks import scored
from mediaman.web.routes.watch.pages import watch_shell

logger = logging.getLogger(__name__)

router = APIRouter()

# How long a poster lookup of an engine title waits on TMDB; the page waits less (hold_posters).
_TMDB_TIMEOUT_S = 3.0


# One bucket per admin across abandon, resume and try-again, which each act on the download engine.
_ITEM_ACTION_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, max_per_day=300, key="actor")


class AbandonRequest(BaseModel):
    seasons: list[int] = Field(default_factory=list)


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
    view: catalog.DownloadView | None,
) -> bool:
    """Whether the title of a recent download is there to play."""
    done = parse_iso_utc(str(item.get("completed_at") or "")) or now_utc()
    return in_library(conn, index, kind_of(item), tmdb_id_of(item), str(item["title"]), done, view)


def _poster(
    item: dict[str, object], index: catalog.LibraryIndex, view: catalog.DownloadView
) -> str:
    """Its poster at mediaman's own address, at the size the strip asks for it: the library's
    where it holds the title, so the address stays the same as TMDB's details come in; else
    TMDB's, or the one TMDB told of its title before; "" when the app knows none."""
    tmdb_id, kind = tmdb_id_of(item), kind_of(item)
    title = str(item["title"])
    # The library may know a show by its TVDB id alone, and under another name.
    ref = (
        held_ref(index, view, kind, tmdb_id, title)
        if tmdb_id
        else library_title(index, kind, tmdb_id, title)
    )
    if ref:
        poster = title_art(ref.partition("-")[2])["poster_url"]
    else:
        poster = tmdb_image_url(item.get("poster_url") or "", "w342") or (
            held_poster(kind, tmdb_id) if tmdb_id else ""
        )
    return sized_poster(poster, STRIP_DRAWN_WIDTH)


def _hold_posters(
    conn: sqlite3.Connection, secret_key: str, items: list[dict[str, object]]
) -> None:
    """Has TMDB asked for the details of the titles that come with no poster and of which none
    are held, so ``_poster`` finds their posters: the engine keeps no pictures.
    The page waits for that no longer than ``catalog.hold_posters`` lets it."""
    wanted: dict[tuple[str, int], dict[str, object]] = {}
    for item in items:
        if item.get("poster_url"):
            continue
        tmdb_id, kind = tmdb_id_of(item), kind_of(item)
        if tmdb_id and not held_poster(kind, tmdb_id):
            wanted[(kind, tmdb_id)] = {"media_type": kind, "id": tmdb_id}
    if not wanted:
        return
    client = TmdbClient.from_db(conn, secret_key, timeout=_TMDB_TIMEOUT_S, retry=False)
    if client is not None:
        catalog.hold_posters(client, list(wanted.values()))


def _scores(
    conn: sqlite3.Connection, items: list[dict[str, object]]
) -> dict[tuple[str, int], dict[str, object]]:
    """What critics scored each of *items* that has a TMDB id, by its kind and id, as the ratings
    cache holds it: {"rt", "imdb"}, either None where only the other is held. Each is noted by
    its title and year, where the engine or TMDB told that, for the background job to ask OMDb of."""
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
                "year": known_year(kind, tmdb_id),
            }
        )
    scored(conn, cards)
    return {
        card["key"]: {"rt": card.get("rt"), "imdb": card.get("imdb")}
        for card in cards
        if "rt" in card or "imdb" in card
    }


# How long the built queue is reused: as long as the shared answer of /api/downloads/strip.
_BUILT_HOLD_S = strip.HOLD_S


def _built(request: Request, conn: sqlite3.Connection) -> DownloadsResponse:
    """The queue as built within the last few seconds, for every caller of the app, else built
    anew: each build asks the engine. A copy, as the callers reshape it. A build
    that began before an item was acted on is answered to its own caller and not held."""
    started = time.monotonic()
    generation = jobs.built_generation()
    held = getattr(request.app.state, "downloads_built", None)
    if held is None or held[2] != generation or started - held[0] >= _BUILT_HOLD_S:
        held = (started, build_downloads_response(conn), generation)
        if jobs.built_generation() == generation:
            request.app.state.downloads_built = held
    return copy.deepcopy(held[1])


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
    viewer is told of an outage only that downloads are not available. Copies: the ring keeps
    the items as they came.
    """
    asked_at = strip.on_page.now()
    data = built
    index = library_of(conn, secret_key)
    active = [*([data["hero"]] if data["hero"] else []), *data["queue"]]
    jobs.mark_other_copy(conn, active, admin=admin)
    replacing = jobs.other_copy_rows(conn, active, admin=admin)
    kept = jobs.kept_rows() if admin else []
    every = [*active, *replacing, *kept, *data["upcoming"], *data["recent"]]
    _hold_posters(conn, secret_key, every)
    # The library's own view, as it was last read.
    held = catalog.download_view()
    scores = _scores(conn, every)

    def shown(item: dict[str, object]) -> dict[str, object]:
        title = item.get("label") or item["title"]
        tmdb_id = tmdb_id_of(item)
        poster = _poster(item, index, held)
        page_item = {
            **item,
            "title": title,
            "poster_url": poster,
            "small_poster_url": small_poster(poster),
            "title_ref": title_ref(index, held, kind_of(item), tmdb_id, str(item["title"])),
            "scores": scores.get((kind_of(item), tmdb_id)) if tmdb_id else None,
        }
        return page_item

    page: DownloadsResponse = {
        **data,
        "hero": shown(data["hero"]) if data["hero"] else None,
        "queue": [shown(item) for item in [*data["queue"], *replacing]],
        "upcoming": [shown(item) for item in data["upcoming"]],
        "recent": [shown(item) for item in data["recent"]],
    }
    if kept:
        page["kept"] = [shown(item) for item in kept]
    # Films' years are asked for only when one is among them.
    films = any(kind_of(item) == "movie" for item in page["recent"])
    view = catalog.download_view() if films else None
    for item in page["recent"]:
        if not _in_library(conn, item, index, view):
            item["readiness"] = "unknown"
    if not admin and data["outage"]:
        page["outage"], page["unreachable"] = VIEWER_OUTAGE, []
    return page, _ring(conn, data, asked_at, index, username, admin=admin)


# The name the tests use for the shared piece.
_for_viewer = jobs.for_viewer
_STATUS = {
    "not_allowed": 403,
    "gone": 404,
    "unavailable": 503,
    "invalid": 400,
    "changed": 409,
    "not_cancellable": 409,
    "not_retryable": 409,
    "failed": 502,
}


def _http(exc: jobs.JobError) -> HTTPException:
    return HTTPException(status_code=_STATUS[exc.code], detail=exc.message)


def _lookup_dl_item(conn: sqlite3.Connection, dl_id: str) -> dict[str, object] | None:
    """Find the queue item a page showed as *dl_id* in a freshly built response, never trusting
    stale client-side state. Raises 503 when the queue cannot be read.
    """
    try:
        return jobs.find_item(build_downloads_response(conn, hints=False), dl_id)
    except jobs.JobError as exc:
        raise _http(exc) from exc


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
    built = _built(request, conn)
    data, ring = _page_payload(conn, config.secret_key, username, built, admin=is_admin)
    jobs.scope(conn, data, username, admin=is_admin)
    return JSONResponse({**data, "strip": ring})


# CSS px of a poster in the Coming up list, the only place it is drawn.
_COMING_DRAWN_WIDTH = 30


def _waiting_titles(conn: sqlite3.Connection, secret_key: str) -> set[tuple[str, int]]:
    return jobs.waiting_titles(conn, secret_key, current)


@router.get("/api/downloads/coming-up")
def downloads_coming_up(
    request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    """What is expected out soon, soonest first: an admin is told of all of it and
    who asked, a viewer only of what they asked for."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    admin = get_user_role(conn, username) == "admin"
    index = library_of(conn, secret_key)
    held = catalog.download_view()
    items: list[dict[str, object]] = []
    for coming, mine, others in jobs.visible_coming(
        conn,
        secret_key,
        user=username,
        admin=admin,
        today=now_utc().date(),
        waiting=_waiting_titles(conn, secret_key),
    ):
        ref = title_ref(index, held, coming.kind, coming.tmdb_id, coming.title)
        year = known_year(coming.kind, coming.tmdb_id)
        own = (
            title_art(ref.partition("-")[2])["poster_url"]
            if ref and catalog.library_href(ref)
            else ""
        )
        item: dict[str, object] = {
            "title": coming.title,
            "kind": coming.kind,
            "date": coming.date,
            "season": coming.season,
            "episode": coming.episode,
            "poster_url": sized_poster(
                own or held_poster(coming.kind, coming.tmdb_id), _COMING_DRAWN_WIDTH
            ),
            "href": title_path(ref, coming.title, year=year) if ref else None,
            "mine": mine,
        }
        if admin:
            item["asked_by"] = others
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
    """Stop wanting a title stuck searching or not out yet, or a download held for want of room.

    Movies and held downloads ignore seasons; a series searched for needs at least one season
    number. Returns 404 if the item is no longer in the queue (another tab abandoned it, or a
    release was just grabbed), 409 if it no longer offers Abandon (it started downloading, or
    has not searched long enough) and 400 for a malformed request (empty seasons on a series).
    """
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            done = jobs.cancel_item(conn, item, user=admin, via="web", seasons=body.seasons)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    return JSONResponse({"ok": True, "abandoned": done})


@router.post("/api/downloads/{dl_id:path}/resume")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_resume(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the item to resume"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Resume a download paused by itself. 404 when it is no longer listed, 409 when it is not
    paused by itself."""
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            jobs.resume_item(item)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        jobs.forget_built()
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    logger.info("downloads.resumed dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/clear")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_clear(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the finished row to clear"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Clear the row of a try for another copy that is over. 404 when it is no longer listed."""
    if not jobs.clear_other_copy(get_db(), dl_id):
        words = "It\u2019s no longer listed."
        return respond_failure(words, status=404, detail=words)
    logger.info("downloads.cleared dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/try-again")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_try_again(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the item to try again"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Drop the download of an item that needs a person, or is held for want of room, and fetch
    another copy. 404 when it is no longer listed, 409 when it is neither."""
    conn = get_db()
    try:
        item = _lookup_dl_item(conn, dl_id)
        if item is None:
            raise HTTPException(status_code=404, detail="It’s no longer in the queue.")
        try:
            ref = jobs.retry_item(item)
        except jobs.JobError as exc:
            raise _http(exc) from exc
    except HTTPException as exc:
        jobs.forget_built()
        words = str(exc.detail)
        return respond_failure(words, status=exc.status_code, detail=words)
    logger.info("downloads.try_again ref=%s by=%s", ref, admin)
    return JSONResponse({"ok": True})


@router.post("/api/downloads/{dl_id:path}/remove")
@rate_limit(_ITEM_ACTION_LIMITER, key="actor")
def downloads_remove(
    request: Request,
    dl_id: str = Path(..., description="dl_id of the kept download to remove"),
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Remove a failed download kept for a video nobody could place, with its folder, and
    nothing else. 404 when it is no longer listed."""
    try:
        jobs.remove_kept(dl_id)
    except jobs.JobError as exc:
        return respond_failure(exc.message, status=_STATUS[exc.code], detail=exc.message)
    logger.info("downloads.kept_removed dl_id=%s by=%s", dl_id, admin)
    return JSONResponse({"ok": True})
