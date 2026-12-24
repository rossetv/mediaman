"""What is downloading, as the Watch page's row and the header's chip show it."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_user
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.downloads import requested, strip, titles
from mediaman.domain.downloads.strip import Answer, Strip, StripItem
from mediaman.domain.engine import current as engine_current
from mediaman.domain.engine.api import Engine, EngineError, EngineUnavailable, TitleKey
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.shared.title_path import title_path
from mediaman.web.repository import asked as asked_repo
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.seen_titles import person_marks
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes._ids import TMDB_ID_MAX
from mediaman.web.routes.poster.fetch import POSTER_WIDTHS, snap_width
from mediaman.web.routes.poster.title_art import title_art
from mediaman.web.routes.watch.card_marks import card_marks, marked, scored

logger = logging.getLogger(__name__)

router = APIRouter()


def is_tmdb_id(tmdb_id: int | None) -> bool:
    """Whether *tmdb_id* can be a TMDB id a title's ref is made of."""
    return tmdb_id is not None and 0 < tmdb_id <= TMDB_ID_MAX


@router.get("/api/downloads/strip")
def api_downloads_strip(
    request: Request, username: str = Depends(get_current_user)
) -> JSONResponse:
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    try:
        answer = current(conn, secret_key)
    except strip.Unavailable:
        return respond_err("busy", status=503)
    admin = get_user_role(conn, username) == "admin"
    payload = payload_for(conn, secret_key, username, answer)
    glance = titles.glance(
        conn,
        secret_key,
        username,
        admin=admin,
        row=asked_repo.row_keys(username),
        of=list_keys_of(payload),
        panel=request.query_params.get("panel") == "1",
    )
    add_listed(payload, cast("dict[str, object]", glance.pop("listed")))
    if admin:
        # Imported here: with the engine off none of it is loaded.
        from mediaman.domain.engine import on_fire

        health = titles.built(conn, secret_key).response.get("health")
        fire = on_fire.call(conn, health.found if health else None, now_utc())
        cast("dict[str, object]", glance["chip"])["fire"] = fire and asdict(fire)
    return respond_ok({**payload, **glance})


def _list_key(item: dict[str, Any]) -> str:
    """The key *item*'s title has in the list: its tmdb_ref's, "" without one."""
    return str(item["tmdb_ref"] or "").removeprefix("tmdb-")


def list_keys_of(payload: dict[str, Any]) -> set[str]:
    """The keys the list may have the titles of *payload* under: a better copy has its own."""
    keys = (_list_key(item) for item in payload["items"])
    return {name for key in keys if key for name in (key, f"{key}:better")}


def add_listed(payload: dict[str, Any], listed: dict[str, object]) -> None:
    """Give each item of *payload* the list's row of its title as "listed", None without one."""
    for item in payload["items"]:
        key = _list_key(item)
        item["listed"] = listed.get(key) or listed.get(f"{key}:better")


def current(conn: sqlite3.Connection, secret_key: str) -> Answer:
    """The shared answer, asked of the services only when the last is past its time. Raises
    strip.Unavailable when there is none and none can be made."""
    return strip.shared.get(lambda before: _make(conn, secret_key, before))


def payload_for(
    conn: sqlite3.Connection, secret_key: str, username: str, answer: Answer
) -> dict[str, Any]:
    """What a page is told, with *username*'s own marks of what is ready, for its card in
    Recently added, and what critics scored each title as the ratings cache holds it: as the
    row's cards have them, and as /api/downloads gives them, as title_ref and scores. Each
    item says whether *username* asked for it (mine) and when (asked_at), for the top bar and
    the row, which show only those: all of them, however many others there are. A viewer is
    told of their own alone. Each poster comes also as small_poster_url, for the small
    drawings of it."""
    asked = requested.mine(conn, username, answer.strip.items)
    admin = get_user_role(conn, username) == "admin"
    shown = strip.payload(
        answer,
        admin=admin,
        keep=asked.keys(),
        only=None if admin else asked,
        soon=None if admin else requested.coming_mine(conn, username, answer.strip.coming),
    )
    scored(conn, shown["items"])
    for item in shown["items"]:
        at = asked.get(item["key"])
        item["mine"] = at is not None
        item["asked_at"] = at.isoformat() if at else None
        rated = "rt" in item or "imdb" in item
        item.update(
            small_poster_url=small_poster(item["poster_url"]),
            title_ref=item["ref"],
            scores={"rt": item.get("rt"), "imdb": item.get("imdb")} if rated else None,
        )
    ready = [i for i in shown["items"] if i["state"] == "ready" and i["tmdb_ref"]]
    if ready:
        marks = card_marks(person_marks(conn, username), TmdbClient.from_db(conn, secret_key))
        seen = lib.seen_refs(conn, username, lib.scanned_library_ids(conn))
        for item in ready:
            held = None if item["ref"].startswith("tmdb-") else item["ref"]
            item.update(lib.mark_fields(held, seen))
            card = marked({**item, "ref": item["tmdb_ref"], "library_ref": held}, marks)
            item.update(level=card["level"], watched=card["watched"])
    return shown


def _make(conn: sqlite3.Connection, secret_key: str, before: Strip) -> Strip:
    data = titles.built(conn, secret_key).response
    now = now_utc()
    items = strip.collect(data, before.items, now)
    titled = tuple(_with_titles(conn, secret_key, items))
    # An engine that cannot be asked lists nothing: what it holds is not done.
    if not data["unreachable"]:
        requested.settle(conn, titled, now, data["upcoming"])
    upcoming = data["upcoming"]
    return Strip(titled, data["outage"], len(upcoming), coming_of(upcoming))


def coming_of(upcoming: list[dict[str, object]]) -> tuple[tuple[str, int], ...]:
    """The kind and TMDB id of each of the titles coming soon that has one."""
    return tuple((kind_of(item), tmdb_id) for item in upcoming if (tmdb_id := tmdb_id_of(item)))


def tmdb_id_of(item: dict[str, object]) -> int | None:
    """The TMDB id of a download, None when it has none."""
    tmdb_id = item.get("tmdb_id")
    return tmdb_id if isinstance(tmdb_id, int) and tmdb_id else None


def kind_of(item: dict[str, object]) -> str:
    return "movie" if item.get("media_type") == "movie" else "tv"


def _with_titles(
    conn: sqlite3.Connection, secret_key: str, items: list[StripItem]
) -> list[StripItem]:
    """*items* with the titles they open and their pictures; TMDB's at mediaman's own address."""
    if not items:
        return []
    index = library_of(conn, secret_key)
    view = catalog.download_view()
    first = set(list(dict.fromkeys(map(strip.title_of, items)))[: strip.MAX_ITEMS])
    titled = [_with_title(item, index, view, shown=strip.title_of(item) in first) for item in items]
    return mark_playable(conn, titled, index, view)


def library_of(conn: sqlite3.Connection, secret_key: str) -> catalog.LibraryIndex:
    """The index of the scanned libraries' titles, as held."""
    return catalog.library_index(
        conn,
        TmdbClient.from_db(conn, secret_key),
        lib.scanned_library_ids(conn),
        lib.library_movies,
        lib.library_shows,
    )


def mark_playable(
    conn: sqlite3.Connection,
    items: list[StripItem],
    index: catalog.LibraryIndex,
    view: catalog.DownloadView | None = None,
) -> list[StripItem]:
    """*items*, of which one that is done but that the library does not hold yet says it was
    added, and is not offered to play; one whose title was deleted after it was done is left
    out, as there is nothing to wait for."""
    now = now_utc()
    shown: list[StripItem] = []
    for item in items:
        if item.state == "ready":
            done = now - timedelta(seconds=strip.READY_S - (item.ready_seconds or 0))
            if not in_library(conn, index, item.kind, item.tmdb_id, item.title, done, view):
                if item.kind == "movie":
                    gone = deleted_since(conn, item, done)
                else:
                    gone = show_deleted_since(conn, item, items, index, done, view)
                if gone:
                    continue
                item = replace(item, line=strip.WAITING_LINE, playable=False)
        shown.append(item)
    return shown


def deleted_since(conn: sqlite3.Connection, item: StripItem, done: datetime) -> bool:
    """Whether *item*'s title, or any season of it, was deleted at or after *done*, the time
    its download was done: by its TMDB id, else by its name."""
    row = conn.execute(
        "SELECT MAX(a.created_at) FROM deleted_media d JOIN audit_log a ON a.id = d.audit_id "
        "WHERE (d.media_type = 'movie') = ? "
        "AND (d.tmdb_id = ? OR ((? IS NULL OR d.tmdb_id IS NULL) AND d.title = ? COLLATE NOCASE))",
        (item.kind == "movie", item.tmdb_id, item.tmdb_id, item.title),
    ).fetchone()
    deleted = parse_iso_utc(row[0]) if row and row[0] else None
    return deleted is not None and deleted >= done


def show_deleted_since(
    conn: sqlite3.Connection,
    item: StripItem,
    items: list[StripItem],
    index: catalog.LibraryIndex,
    done: datetime,
    view: catalog.DownloadView | None,
) -> bool:
    """Whether the show of *item* is gone by a delete: the library holds none of it, none of it
    is still coming, a season was deleted since *done*, and the library was read since then, or
    what the download brought may only be waiting for that."""
    if library_title(index, item.kind, item.tmdb_id, item.title, view=view) is not None:
        return False
    if any(
        other.state != "ready"
        and other.kind == item.kind
        and (
            other.tmdb_id == item.tmdb_id
            if other.tmdb_id and item.tmdb_id
            else other.title.casefold() == item.title.casefold()
        )
        for other in items
    ):
        return False
    if not deleted_since(conn, item, done):
        return False
    row = conn.execute("SELECT MAX(last_scanned_at) FROM media_items").fetchone()
    read = parse_iso_utc(row[0]) if row and row[0] else None
    return read is not None and read >= done


def in_library(
    conn: sqlite3.Connection,
    index: catalog.LibraryIndex,
    kind: str,
    tmdb_id: int | None,
    title: str,
    done: datetime,
    view: catalog.DownloadView | None = None,
) -> bool:
    """Whether the library holds a title ("movie" or a show's) whose download was done at
    *done*: of a show, only once the library was read after that, as the episodes it brought
    are not there before."""
    ref = library_title(index, kind, tmdb_id, title, view=view)
    if ref is None:
        return False
    if kind == "movie":
        return True
    row = conn.execute(
        "SELECT MAX(last_scanned_at) FROM media_items WHERE show_rating_key = ?",
        (ref.partition("-")[2],),
    ).fetchone()
    read = parse_iso_utc(row[0]) if row else None
    return read is not None and read >= done


# CSS px of the strip's poster at its widest: the Downloading page's card in a touch screen's row.
STRIP_DRAWN_WIDTH = 170
# CSS px of the widest small poster: the Downloading row's; the top bar's list draws 36 to 40.
SMALL_DRAWN_WIDTH = 52
_TMDB_POSTER = "/api/watch/img/tmdb/w342/"
_TMDB_SMALL_POSTER = "/api/watch/img/tmdb/w185/"


def sized_poster(url: str, drawn: int) -> str:
    """*url*, a poster at mediaman's own address, asking for one that covers *drawn* CSS px
    at twice the pixels: the library's at the narrowest of its widths that does, TMDB's at
    w185 where that does."""
    if url.startswith("/api/poster/") and "?" not in url:
        return f"{url}?w={snap_width(str(drawn * 2), POSTER_WIDTHS, POSTER_WIDTHS[-1])}"
    if drawn * 2 <= 185:
        return url.replace(_TMDB_POSTER, _TMDB_SMALL_POSTER, 1)
    return url


def small_poster(url: str) -> str:
    """*url*, a poster sized_poster gave, as small_poster_url: at SMALL_DRAWN_WIDTH."""
    return sized_poster(url.partition("?w=")[0], SMALL_DRAWN_WIDTH)


def _with_title(
    item: StripItem, index: catalog.LibraryIndex, view: catalog.DownloadView, *, shown: bool
) -> StripItem:
    poster = catalog.tmdb_image_url(item.poster_url, "w342") or ""
    kind = "movie" if item.kind == "movie" else "tv"
    if item.tmdb_id is None or not is_tmdb_id(item.tmdb_id):
        poster = poster or _library_poster(index, kind, None, item.title)
        return replace(item, poster_url=sized_poster(poster, STRIP_DRAWN_WIDTH))
    held = held_ref(index, view, kind, item.tmdb_id, item.title)
    ref = held or f"tmdb-{kind}-{item.tmdb_id}"
    art = ""
    year = _engine_year(kind, item.tmdb_id)
    if shown:
        known = held_told(kind, item.tmdb_id)
        poster = poster or known.get("poster_url") or ""
        art = art or known.get("backdrop_url") or ""
        told = known.get("year")
        year = year or (told if isinstance(told, int) and told > 0 else None)
    art = art or item.art_url
    if held is not None:
        own = title_art(held.partition("-")[2])
        # Over TMDB's, so its address stays the same as TMDB's details come in.
        poster = own["poster_url"]
        # The row draws it about 340 px wide, so the narrower backdrop is enough.
        art = art or f"{own['backdrop_url']}&w=1280"
    poster = poster or _library_poster(index, kind, item.tmdb_id, item.title)
    return replace(
        item,
        ref=ref,
        href=catalog.library_href(held, item.title, year=year)
        or title_path(ref, item.title, year=year),
        poster_url=sized_poster(poster, STRIP_DRAWN_WIDTH),
        art_url=art,
        year=year,
        size_bytes=_file_size(item) if item.state == "ready" else None,
    )


def held_ref(
    index: catalog.LibraryIndex, view: catalog.DownloadView, kind: str, tmdb_id: int, title: str
) -> str | None:
    """The library title ("movie" or a show's) a download of TMDB's *tmdb_id* ("movie" or
    "tv") opens; None when the library does not hold it."""
    held = index.library_ref(kind, tmdb_id, title, view, year=_film_year(kind, tmdb_id, view))
    if kind == "movie" and index.tmdb_of.get(held or "", tmdb_id) != tmdb_id:
        held = None  # a film is held under its own TMDB id; library_ref checks a show's
    return held or library_title(index, kind, tmdb_id, title, view=view)


def title_ref(
    index: catalog.LibraryIndex,
    view: catalog.DownloadView,
    kind: str,
    tmdb_id: int | None,
    title: str,
) -> str | None:
    """The ref a download's title sheet opens at, as the row's cards have it: the library's
    title where it is held, else TMDB's; None without a TMDB id."""
    if tmdb_id is None or not is_tmdb_id(tmdb_id):
        return None
    return held_ref(index, view, kind, tmdb_id, title) or f"tmdb-{kind}-{tmdb_id}"


def library_title(
    index: catalog.LibraryIndex,
    kind: str,
    tmdb_id: int | None,
    title: str,
    year: int | None = None,
    view: catalog.DownloadView | None = None,
) -> str | None:
    """The library title ("movie" or a show's) by its TMDB id where that is known; else the
    one of its title, with no TMDB id of its own where the title's is known, and of its year
    where both are known: *year*, else the one TMDB told before, else the engine's of a film
    (when *view* is given). None when it is not held."""
    movie = kind == "movie"
    found = (index.movies_by_tmdb if movie else index.shows_by_tmdb).get(tmdb_id or 0)
    if found is not None:
        return found
    by_title = index.movies_by_title if movie else index.shows_by_title
    held = by_title.get(catalog.normalise_title(title))
    if held is None or (tmdb_id and held in index.tmdb_of):
        return None
    held_year = index.year_of.get(held)
    if held_year and not year and tmdb_id:
        year = _year_told(kind, tmdb_id, view)
    # One apart is one title, dated by two of its releases.
    return None if year and held_year and abs(year - held_year) > 1 else held


def _year_told(kind: str, tmdb_id: int, view: catalog.DownloadView | None) -> int | None:
    """The year TMDB told of a title before; of a film it told none of, the engine's."""
    told = held_told("movie" if kind == "movie" else "tv", tmdb_id).get("year")
    if isinstance(told, int):
        return told
    return _film_year(kind, tmdb_id, view)


def _film_year(kind: str, tmdb_id: int, view: catalog.DownloadView | None) -> int | None:
    if kind != "movie" or view is None:
        return None
    return _engine_year(kind, tmdb_id)


def _engine() -> Engine | None:
    """The engine while it can be asked, else None, when nothing is known of a title's year or
    files."""
    try:
        return engine_current.engine()
    except EngineUnavailable:
        return None


def _engine_year(kind: str, tmdb_id: int) -> int | None:
    if (engine := _engine()) is None:
        return None
    try:
        title = engine.title_for("movie" if kind == "movie" else "tv", tmdb_id=tmdb_id)
    except EngineError:
        return None
    year = title.year if title else None
    return year if isinstance(year, int) and year > 0 else None


def known_year(kind: str, tmdb_id: int) -> int | None:
    """The year the engine gives of a film ("movie") or show ("tv"), else the one TMDB told
    before; None when neither is known. Nobody is asked."""
    if year := _engine_year(kind, tmdb_id):
        return year
    told = held_told(kind, tmdb_id).get("year")
    return told if isinstance(told, int) and told > 0 else None


def _library_poster(index: catalog.LibraryIndex, kind: str, tmdb_id: int | None, title: str) -> str:
    ref = library_title(index, kind, tmdb_id, title)
    return title_art(ref.partition("-")[2])["poster_url"] if ref else ""


def held_poster(kind: str, tmdb_id: int) -> str:
    """The poster TMDB told of a title before, at mediaman's own address; "" when none."""
    return str(held_told(kind, tmdb_id).get("poster_url") or "")


def held_told(kind: str, tmdb_id: int) -> dict[str, Any]:
    """What TMDB told of a title before: nobody waits on it here."""
    try:
        return catalog.held_details(kind, tmdb_id) or {}
    except Exception:  # whatever its last ask failed with, kept for a while
        logger.warning("Failed to read what is held of %s %s", kind, tmdb_id, exc_info=True)
        return {}


def _file_size(item: StripItem) -> int | None:
    """How many bytes the engine's files of a film hold; None of a show."""
    if item.kind != "movie" or item.tmdb_id is None or (engine := _engine()) is None:
        return None
    try:
        files = engine.files_of(TitleKey("movie", item.tmdb_id))
    except EngineError:
        return None
    return sum(f.size_bytes for f in files) or None
