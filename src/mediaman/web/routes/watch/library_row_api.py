"""The Watch page's rows of library titles a page at a time, in any of their orders."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.library import catalog
from mediaman.domain.library.scanner.scheduler import bring_library_sync_forward
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.repository import watch_library as lib
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.watch import all_titles
from mediaman.web.routes.watch.library_order import is_place, library_page
from mediaman.web.routes.watch.pages import (
    ROW_PAGE_SIZE,
    recently_added,
    title_cards,
)
from mediaman.web.routes.watch.title_seasons import ARR_WAIT_S

router = APIRouter()

#: The most ids of each kind one ask after titles on their way back may name.
_AGAIN_MOST = 200
#: The most digits an id in such a list may have.
_ID_MOST_DIGITS = 18


@router.get("/api/watch/library/{kind}/row")
def api_watch_library_row(
    request: Request,
    kind: str,
    after: str = "",
    sort: lib.TitleOrder = "added",
    type_: Annotated[str, Query(alias="type")] = "",
    only: str = "",
    limit: Annotated[int, Query(ge=1, le=60)] = ROW_PAGE_SIZE,
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """The cards of one row (movies, tv, anime or recent) past *after*, where a page of
    the same *sort* ended. Of library, which is All titles, those of *type*, or the one named *only*."""
    if kind not in ("movies", "tv", "anime", "recent", "library"):
        return respond_err("not_found", status=404)
    if kind != "library" and sort in all_titles.ADMIN_SORTS:
        return respond_err("invalid_request", status=400)
    if after and not is_place(after):
        return respond_err("invalid_request", status=400)
    conn = get_db()
    libraries = lib.scanned_library_ids(conn)
    now = now_utc()
    if kind == "library":
        # Evicted cards say how far each is on its way back, as Radarr and Sonarr have it.
        arr = (
            catalog.arr_view(conn, request.app.state.config.secret_key, wait_s=ARR_WAIT_S)
            if type_ == "evicted"
            else None
        )
        return _library(conn, username, libraries, after, sort, type_, only, limit, now, arr)
    titles: list[lib.LibraryMovie | lib.LibraryShow] = []
    if kind in ("movies", "recent"):
        titles += lib.library_movies(conn, libraries)
    if kind != "movies":
        titles += [
            s
            for s in lib.library_shows(conn, libraries)
            if kind == "recent" or s.anime == (kind == "anime")
        ]
    if kind == "recent":
        titles = recently_added(titles, now)
    order = cast(lib.RowOrder, sort)
    page, end = library_page(conn, username, libraries, titles, order, limit, after)
    items = title_cards(conn, username, libraries, page, now)
    return respond_ok({"items": items, "next": end, "total": len(titles)})


@router.get("/api/watch/again")
def api_watch_again(
    request: Request,
    movie: str = "",
    show: str = "",
    tvdb: str = "",
    username: str = Depends(get_current_user),
) -> JSONResponse:
    """Where each evicted film and season of these ids is on its way back: films by *movie*,
    shows by *show* (TMDB ids), shows by *tvdb*, each a comma-separated list. One the library
    holds again is not among them, so a title asked after and not answered is back, unless it is
    a show named in "unresolved", which Sonarr's cache could not tie to the ids its seasons were
    evicted under; one an admin has deleted since is among them, at the step "gone"."""
    movies, shows, tvdbs = _ids(movie), _ids(show), _ids(tvdb)
    if movies is None or shows is None or tvdbs is None:
        return respond_err("invalid_request", status=400)
    if not (movies or shows or tvdbs):
        return respond_ok({"titles": []})
    conn = get_db()
    arr = catalog.arr_view(conn, request.app.state.config.secret_key, wait_s=ARR_WAIT_S)
    show_of_tvdb = {t: s for s in shows if (t := arr.tvdb_id(s))}
    found = lib.evicted_titles(
        conn,
        lib.scanned_library_ids(conn),
        tmdb_ids=movies | shows,
        tvdb_ids=tvdbs | show_of_tvdb.keys(),
        gone=True,
    )
    keep_free_gb = read_eviction_config(conn).keep_free_gb
    admin = get_user_role(conn, username) == "admin"
    titles = []
    for e in found:
        fields = (
            {"step": "gone", "pct": None}
            if e.gone
            else all_titles.evicted_fields(e, arr, keep_free_gb, admin=admin)
        )
        tmdb_id = e.tmdb_id
        if e.season_number is not None and e.tvdb_id:
            tmdb_id = tmdb_id or show_of_tvdb.get(e.tvdb_id) or arr.tmdb_id_for_tvdb(e.tvdb_id)
        titles.append(
            {
                "tmdb_id": tmdb_id,
                "tvdb_id": e.tvdb_id,
                "season": e.season_number,
                "step": fields["step"],
                "pct": fields["pct"],
            }
        )
    if any(t["step"] == "arriving" for t in titles):
        # The file is in: the library shows it once it has synced, so that is not left to its turn.
        bring_library_sync_forward()
    named = {t["tmdb_id"] for t in titles}
    unresolved = sorted(s for s in shows if not arr.tvdb_id(s) and s not in named)
    return respond_ok({"titles": titles, "unresolved": unresolved})


def _ids(value: str) -> set[int] | None:
    """The ids of a comma-separated list; None for one that is not a short list of them."""
    if not value:
        return set()
    parts = value.split(",")
    if len(parts) > _AGAIN_MOST or not all(
        p.isascii() and p.isdigit() and len(p) <= _ID_MOST_DIGITS for p in parts
    ):
        return None
    return {int(p) for p in parts}


def _library(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    after: str,
    sort: lib.TitleOrder,
    type_: str,
    only: str,
    limit: int,
    now: datetime,
    arr: catalog.ArrView | None,
) -> JSONResponse:
    admin = get_user_role(conn, username) == "admin"
    if not admin and (sort in all_titles.ADMIN_SORTS or type_ in all_titles.ADMIN_TYPES):
        return respond_err("forbidden", status=403)
    if all_titles.known_type(type_, admin) != type_:
        return respond_err("invalid_request", status=400)

    def read() -> dict[str, Any]:
        movies = lib.library_movies(conn, libraries)
        shows = lib.library_shows(conn, libraries)
        by_ref: dict[str, lib.LibraryMovie | lib.LibraryShow] = {
            **{f"movie-{m.key}": m for m in movies},
            **{f"show-{s.key}": s for s in shows},
        }

        def cards_of(refs: list[str]) -> dict[str, dict[str, Any]]:
            cards = title_cards(conn, username, libraries, [by_ref[r] for r in refs], now)
            return dict(zip(refs, cards, strict=True))

        library = all_titles.load(conn, username, libraries, movies, shows, admin=admin, arr=arr)
        if only:
            return all_titles.one_of(conn, library, cards_of, only, type_=type_, sort=sort, now=now)
        return all_titles.page_of(
            conn,
            username,
            libraries,
            library,
            cards_of,
            type_=type_,
            sort=sort,
            limit=limit,
            now=now,
            after=after,
        )

    return respond_ok(all_titles.in_one_read(conn, read))


__all__ = ["router"]
