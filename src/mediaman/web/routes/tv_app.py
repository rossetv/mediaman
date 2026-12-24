"""The TV's own app: what it browses, as the person chosen on it, under ``/api/tv/device/app``.

Each route takes the person from `mediaman.domain.auth.tv_viewer.device_viewer` and is the twin of a
route on the viewer allowlist, named in ``tv_viewer.VIEWER_TWINS``: it calls that route's own
function as the person, so it has their rights and their limits, and nothing more. Picture
addresses in what it answers are turned into this TV's own (``tv_viewer.img_url``), since the TV
holds no session to load the others with.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections.abc import Callable, Coroutine, Mapping, Sequence
from concurrent.futures import Future, wait
from functools import cache
from typing import Annotated, Any, cast
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import Response

from mediaman.domain.auth import tv_viewer
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.tv_viewer import Viewer, device_viewer
from mediaman.domain.downloads import card_words, strip, titles
from mediaman.domain.downloads.queue import DownloadsResponse
from mediaman.domain.library import catalog
from mediaman.domain.media_actions import jobs, withdraw
from mediaman.domain.setup.progress import setup_note
from mediaman.platform.db import get_db
from mediaman.platform.idle_pool import IdlePool
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.settings_reader import plex_is_configured
from mediaman.shared.title_states import (
    ACTION_IN_LIBRARY,
    ACTION_PARTIAL,
    ACTION_WAITING_FOR_SPACE,
    TELLING_ORDER,
)
from mediaman.web.repository import seen_titles
from mediaman.web.repository import tv as repo
from mediaman.web.repository import watch_library as lib
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes import downloads_strip
from mediaman.web.routes._ids import RowId
from mediaman.web.routes.downloads_act import _PRESS_LOCK
from mediaman.web.routes.downloads_strip import api_downloads_strip
from mediaman.web.routes.library_api.redownload import _RedownloadRequest, api_media_redownload
from mediaman.web.routes.search import assist
from mediaman.web.routes.search.download import _DownloadRequest, api_download
from mediaman.web.routes.watch import pages, title_now
from mediaman.web.routes.watch.another_copy_api import _Ask, another_copy_state, get_another_copy
from mediaman.web.routes.watch.asked_api import api_watch_asked, owed_cards, ready_cards
from mediaman.web.routes.watch.browse_api import (
    _KeepBody,
    _UnkeepBody,
    api_watch_keep,
    api_watch_search,
    api_watch_unkeep,
)
from mediaman.web.routes.watch.catalog_api import (
    REF_RE,
    api_watch_search_tmdb,
    api_watch_title,
    api_watch_title_season,
)
from mediaman.web.routes.watch.explore_api import api_watch_person
from mediaman.web.routes.watch.library_row_api import api_watch_library_row
from mediaman.web.routes.watch.next_api import api_watch_next
from mediaman.web.routes.watch.recommended_api import api_watch_recommended
from mediaman.web.routes.watch.stream_api import _StreamRoute
from mediaman.web.routes.watch.title_now import api_watch_title_now

logger = logging.getLogger(__name__)

router = APIRouter(route_class=_StreamRoute)

_DeviceViewer = Annotated[Viewer | Response, Depends(device_viewer)]

_MAX_BODY_BYTES = 16 * 1024
_MAX_QUERY = 200
# TMDB is asked only for a search this long; the library is searched from the first letter.
_TMDB_MIN_CHARS = 3
_LIBRARY_ROWS = {"recent": "Recently added", "movies": "Movies", "tv": "TV", "anime": "Anime"}
# Home waits this long for its rows, made side by side; one still being made is left to come later.
_ROW_DEADLINE_S = 4.0
# Eight threads: one Home has eight rows, so all are made side by side; a second Home at once waits.
_HOME_ROWS = IdlePool(8, "tv-home")
# A person's row still being made, by (username, row id): a Home opened meanwhile waits on it, so a
# row that hangs holds one thread of the pool, never one more for each Home opened.
_MAKING: dict[tuple[str, str], Future[tuple[Any, str | None]]] = {}
_MAKING_LOCK = threading.Lock()
# Per TV token: keeps and their undo are writes, held to fewer than the reads.
_KEEPS = RateLimiter(max_attempts=30, window_seconds=60, key="actor")

# A width a TV or a page says: a few ASCII digits, never a digit int() refuses or a number past use.
_WIDTH = re.compile(r"[0-9]{1,5}")
_PLEX_PICTURE = re.compile(r"/api/(?:poster|watch/thumb)/([0-9]{1,18})(?:\?(.*))?")
_TMDB_PICTURE = re.compile(
    r"(?:https://image\.tmdb\.org/t/p|/api/watch/img/tmdb|/api/img/tmdb)"
    r"/([a-z0-9]{1,16})/([A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp))(?:\?.*)?"
)
_TMDB_PATH = re.compile(r"/([A-Za-z0-9_-]{1,64}\.(?:jpg|jpeg|png|webp))")
_TMDB_WIDTHS = (185, 342, 500, 780, 1280)
# The widths a picture is asked for on the app's 1920 px stage, whatever width the web page asks:
# the narrowest kept size that covers it as drawn, grown under the focus. A poster card is 260 px
# wide; a wide card (a still, Continue watching's posters) 437 px.
_CARD_WIDTH = 300
_WIDE_WIDTH = 480
# A film's page draws its poster 400 px wide on that stage.
_FILM_POSTER_WIDTH = 400
_POSTER_KEYS = frozenset({"poster", "poster_url", "poster_urls", "poster_path"})
# The app draws a 1920 px stage, scaled to the screen: a smaller screen is sent smaller pictures.
_STAGE_WIDTH = 1920
_LEAST_SCALE = 0.25
#: Keys whose value is a picture: one this TV cannot be given an address for is left out.
_PICTURE_KEYS = frozenset(
    {
        "poster",
        "poster_url",
        "poster_urls",
        "poster_path",
        "backdrop_url",
        "profile_url",
        "photo_url",
        "art_url",
        "thumb_url",
    }
)
_PLAY_HREF = re.compile(r"/watch/play/([0-9]{1,18})(?:\?.*)?")
_TITLE_HREF = re.compile(r"/watch/(movie|show)/([0-9]{1,18})")


class _Keep(_KeepBody):
    model_config = ConfigDict(extra="forbid")


class _Unkeep(_UnkeepBody):
    model_config = ConfigDict(extra="forbid")


class _Stop(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(max_length=40)


def _read[M: BaseModel](model: type[M]) -> Callable[[Request], Coroutine[Any, Any, M]]:
    """A dependency that reads the body as *model*, as every device route reads one."""

    async def read(request: Request) -> M:
        raw = await request.body()
        try:
            if len(raw) <= _MAX_BODY_BYTES:
                return model.model_validate_json(raw)
        except ValidationError:
            pass
        raise HTTPException(status_code=422, detail="That request couldn’t be read.")

    return read


def _allowed(
    limiter: Callable[[], RateLimiter],
) -> Callable[[Viewer | Response], Viewer | Response]:
    """A dependency giving the person to act as; the refusal for a TV with nobody to act as, or
    one that asks too often."""

    def check(viewer: _DeviceViewer) -> Viewer | Response:
        if isinstance(viewer, Response):
            return viewer
        return tv_viewer.limited(limiter(), viewer.key) or viewer

    return check


_ReadsViewer = Annotated[Viewer | Response, Depends(_allowed(lambda: tv_viewer.READS))]
_KeepsViewer = Annotated[Viewer | Response, Depends(_allowed(lambda: _KEEPS))]
_RequestsViewer = Annotated[Viewer | Response, Depends(_allowed(lambda: tv_viewer.REQUESTS))]


# ── pictures and cards ──


def _tmdb_kind(size: str, scale: float = 1.0) -> str:
    """The TMDB size for a picture the page asks for at *size*, on a screen *scale* of the stage."""
    width = int(size[1:]) if size[:1] == "w" and size[1:].isdigit() else None
    if size == "original" or (width is not None and width > _TMDB_WIDTHS[-1]):
        width = _TMDB_WIDTHS[-1]
    elif width is None:
        width = 500
    return f"tmdb-w{next(w for w in _TMDB_WIDTHS if w >= math.ceil(width * scale))}"


def _scale(request: Request) -> float:
    """The share of the app's stage the TV's screen is, by the width its page says it has."""
    width = request.headers.get("x-tv-width", "")
    if not _WIDTH.fullmatch(width):
        return 1.0
    return min(1.0, max(_LEAST_SCALE, int(width) / _STAGE_WIDTH))


def _art(request: Request, held: repo.Tv, key: str, scale: float) -> str:
    """This TV's address of a title's Plex backdrop, at the width its screen draws the stage."""
    address = tv_viewer.img_url(request, held, "plex-art", key)
    return f"{address}&w={round(_STAGE_WIDTH * scale)}"


def _picture(
    request: Request,
    held: repo.Tv,
    value: str,
    *,
    named: bool,
    drawn: int | None = None,
    scale: float = 1.0,
) -> str | None:
    """This TV's address of the picture *value* names, *drawn* that wide on the stage where
    known, for a screen *scale* of the stage; None for one it has no address for."""
    if (plex := _PLEX_PICTURE.fullmatch(value)) is not None:
        query = parse_qs(plex.group(2) or "")
        if "source" in query:
            return None
        kind = {None: "plex", "art": "plex-art"}.get(query.get("kind", [None])[0])
        if kind is None:
            return None
        if kind == "plex-art":
            return _art(request, held, plex.group(1), scale)
        address = tv_viewer.img_url(request, held, kind, plex.group(1))
        return f"{address}&w={math.ceil((drawn or _CARD_WIDTH) * scale)}"
    if (tmdb := _TMDB_PICTURE.fullmatch(value)) is not None:
        size = f"w{drawn}" if drawn else tmdb.group(1)
        return tv_viewer.img_url(request, held, _tmdb_kind(size, scale), tmdb.group(2))
    if named and (path := _TMDB_PATH.fullmatch(value)) is not None:
        kind = _tmdb_kind(f"w{drawn or _CARD_WIDTH}", scale)
        return tv_viewer.img_url(request, held, kind, path.group(1))
    return None


def _pictures(
    request: Request, held: repo.Tv, value: Any, key: str = "", scale: float = 1.0
) -> Any:
    """*value* with every picture address in it made this TV's own, for a screen *scale* of the
    stage."""
    if isinstance(value, dict):
        return {k: _pictures(request, held, v, k, scale) for k, v in value.items()}
    if isinstance(value, list):
        return [_pictures(request, held, v, key, scale) for v in value]
    if isinstance(value, str):
        named = key in _PICTURE_KEYS
        drawn = _WIDE_WIDTH if key == "thumb_url" else _CARD_WIDTH if key in _POSTER_KEYS else None
        shown = _picture(request, held, value, named=named, drawn=drawn, scale=scale)
        if shown is not None or named:
            return shown
    return value


def _body(answer: Response) -> Any:
    return json.loads(bytes(answer.body))


def _relay(request: Request, viewer: Viewer, answer: Response, **extra: Any) -> Response:
    """The twin's *answer* as the TV is given it: its pictures this TV's own."""
    shown = _pictures(request, viewer.tv, _body(answer), scale=_scale(request))
    if isinstance(shown, dict):
        shown.update(extra)
    relayed = JSONResponse(shown, status_code=answer.status_code)
    if "retry-after" in answer.headers:
        relayed.headers["Retry-After"] = answer.headers["retry-after"]
    return relayed


_COMING = (
    "downloading",
    "importing",
    "queued",
    "needs_attention",
    "waiting_for_space",
    "searching",
    "stuck",
    "wanted",
)

_TMDB_REF = re.compile(r"tmdb-(movie|tv)-(\d{1,10})")

#: (state, percent) of each title the downloads strip holds, by its refs.
Held = dict[str, tuple[str, int]]


def _strip_state(state: object, space: object) -> str:
    """The state the strip says of a download, one that waits for room told as that."""
    return ACTION_WAITING_FOR_SPACE if space else str(state)


def _said_of(state: object, space: object, looking: object) -> str:
    """The TV's word for it: a title no search runs for is only wanted."""
    said = _strip_state(state, space)
    return "wanted" if said in ("searching", "stuck") and looking is False else said


def _telling_last(items: Sequence[strip.StripItem]) -> list[strip.StripItem]:
    """*items* with the most telling last: of several of one title it stands, told after the rest."""
    return sorted(
        items,
        key=lambda i: TELLING_ORDER.index(_strip_state(i.state, i.space)),
        reverse=True,
    )


def _strip_held(request: Request) -> Held:
    """What Home's Downloads row says of each title it holds, for every other place to say the
    same; nothing where the strip cannot be had."""
    try:
        answer = downloads_strip.current(get_db(), request.app.state.config.secret_key)
    except strip.Unavailable:
        return {}
    held: Held = {}
    for item in _telling_last(answer.strip.items):
        said = (_said_of(item.state, item.space, item.looking), item.percent)
        if item.tmdb_id:
            held[f"tmdb-{'movie' if item.kind == 'movie' else 'tv'}-{item.tmdb_id}"] = said
        if item.ref:
            held[item.ref] = said
    return held


def _held_as(
    state: object, done: object, refs: tuple[object, ...], held: Held
) -> tuple[object, object]:
    """(state, percent) of a title as Watch's answer has them, unless the strip holds it under
    one of *refs*: then as the strip has them. A title only wanted, with no download, is
    "wanted", never "queued"."""
    hit = next((held[r] for r in refs if isinstance(r, str) and r in held), None)
    if hit is not None:
        return hit
    return ("wanted" if state == "queued" else state), done


def _coming(state: object, done: object) -> str | None:
    """What a title on its way is doing, in the TV's words; None for one not on its way."""
    if state == "almost_ready" or (
        state == "downloading" and isinstance(done, int | float) and done >= 100
    ):
        state = "importing"
    return state if state in _COMING else None


def _card(
    request: Request,
    held: repo.Tv,
    raw: dict[str, Any],
    strip_held: Held,
    here: Callable[[], frozenset[str]],
    drawn: int = _CARD_WIDTH,
) -> dict[str, Any] | None:
    """One card as the TV shows it, from a card of any of the Watch page's rows; None for one
    that names no title the TV can open. *here* reads the names of the TV's people."""
    ref = raw.get("library_ref") or raw.get("dismiss_ref") or raw.get("ref")
    href = raw.get("href")
    href = href if isinstance(href, str) else ""
    if not isinstance(ref, str) and (titled := _TITLE_HREF.fullmatch(href)) is not None:
        ref = f"{titled.group(1)}-{titled.group(2)}"
    if not isinstance(ref, str) and isinstance(raw.get("tmdb_ref"), str):
        ref = raw["tmdb_ref"]
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref):
        return None
    played = _PLAY_HREF.fullmatch(href)
    rating_key = played.group(1) if played else None
    if rating_key is None and ref.startswith("movie-"):
        rating_key = ref.removeprefix("movie-")
    show = raw.get("kind") in ("show", "tv") or ref.startswith(("show-", "tmdb-tv-"))
    pct = raw.get("progress_pct")
    refs = (raw.get("tmdb_ref"), raw.get("ref"), ref)
    if "download_state" in raw:
        state, done = _held_as(raw["download_state"], raw.get("download_pct"), refs, strip_held)
    else:
        # The Downloads row's own cards are the strip's.
        state = _said_of(raw.get("state"), raw.get("space"), raw.get("looking"))
        done = raw.get("percent")
    year = raw.get("year")
    poster = raw.get("poster_url")
    if isinstance(poster, str):
        poster = _picture(request, held, poster, named=True, drawn=drawn, scale=_scale(request))
    return {
        "ref": ref,
        "rating_key": rating_key,
        "title": str(raw.get("title") or ""),
        "year": year if isinstance(year, int) and not isinstance(year, bool) else None,
        "kind": "show" if show else "movie",
        "poster": poster if isinstance(poster, str) else None,
        "backdrop": (
            _art(request, held, ref.partition("-")[2], _scale(request))
            if ref.startswith(("movie-", "show-"))
            else None
        ),
        "progress": pct / 100 if isinstance(pct, int | float) and pct else None,
        "state": _coming(state, done),
        "together": _watched_with(here, raw.get("together")),
    }


def _watched_with(here: Callable[[], frozenset[str]], shared: Any) -> dict[str, Any] | None:
    """Whom a card's person watches its title with, of this TV's people: the TV has their
    pictures, and a play on it is theirs too. Those of another TV are not named on this one."""
    if not isinstance(shared, dict):
        return None
    names = [name for name in shared["names"] if name in here()]
    return {"label": pages.with_words(names)[0], "names": names} if names else None


def _on_its_way(raws: Any) -> list[Any]:
    """Library titles found, each said as the Downloads row says it where the row holds it."""
    return [{"download_state": None, **raw} if isinstance(raw, dict) else raw for raw in raws or []]


def _cards(
    request: Request,
    held: repo.Tv,
    raws: Any,
    strip_held: Held | None = None,
    found_fields: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    row: str = "",
) -> list[dict[str, Any]]:
    """*raws* as cards, said as the strip says them: as read once by the caller, or read now.
    *found_fields* gives each card what else a found title says, from its raw; a card on its way
    that has none is given its row of Downloads, for the words of it. The cards of the *row*
    Continue watching are the app's wide ones."""
    if strip_held is None:
        strip_held = _strip_held(request)
    # Read once for all the cards, and only where one is of a title watched together.
    here = cache(lambda: frozenset(repo.people(get_db(), held.id)))
    drawn = _WIDE_WIDTH if row == "continue" else _CARD_WIDTH
    coming = cache(lambda: _coming_fields(request, held.owner or ""))
    cards = []
    for raw in raws:
        if isinstance(raw, dict) and (card := _card(request, held, raw, strip_held, here, drawn)):
            if found_fields is not None:
                card |= found_fields(raw)
            elif card["state"]:
                card |= coming()(raw)
            cards.append(card)
    return cards


# ── what was asked for ──

# Web addresses, and presses the TV has none of.
_NOT_FOR_TV = frozenset({"href", "poster_url", "can", "episodes"})


def _download(item: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A viewer's row of Downloads as the TV is given it, for the web's own words of it; what
    plays is named by its rating key."""
    if item is None:
        return None
    told = {key: value for key, value in item.items() if key not in _NOT_FOR_TV}
    play = _PLAY_HREF.fullmatch(told.get("play") or "")
    told["play"] = play[1] if play else None
    if told.get("state") == "coming":
        # The day's sentence is the server's, as on the title's page.
        kind, _, number = str(told["key"]).partition("-")
        says = number.isdecimal() and catalog.download_view().says(kind, int(number))
        if says:
            told["says"] = says["text"]
    return told


def _asked_card(
    request: Request, held: repo.Tv, raw: Mapping[str, Any], here: Callable[[], frozenset[str]]
) -> dict[str, Any] | None:
    """A card of the web's row of what was asked for, as the TV shows it; None for one that
    names no title the TV can open."""
    # A season on its way of a show the library holds opens the library's show.
    shaped = {**raw, "library_ref": raw.get("library_ref") or raw.get("held_ref")}
    card = _card(request, held, shaped, {}, here)
    if card is None:
        return None
    if play := _PLAY_HREF.fullmatch(raw.get("play") or ""):
        card["rating_key"] = play[1]
    card.update(
        state=None,
        key=raw["key"],
        asked_state=raw.get("state"),
        release_date=raw.get("release_date"),
        comes=raw.get("comes"),
        ready_note=raw.get("ready_note") or "",
        arrival=raw.get("arrival"),
        arrivals=raw.get("arrivals"),
        new_season=raw.get("new_season"),
    )
    return card


def _row_card(
    request: Request, held: repo.Tv, row: Mapping[str, Any], here: Callable[[], frozenset[str]]
) -> dict[str, Any] | None:
    """The card of a title Downloads lists and the row of what was asked for does not."""
    kind, _, number = str(row["key"]).partition("-")
    if not number.isdecimal():
        return None
    told = downloads_strip.held_told(kind, int(number))
    raw = {
        "ref": f"tmdb-{kind}-{number}",
        "key": row["key"],
        "kind": "movie" if kind == "movie" else "show",
        "title": row["title"],
        "year": told.get("year"),
        "poster_url": row["poster_url"] or told.get("poster_url"),
        "download_state": None,
    }
    return _asked_card(request, held, raw, here)


def _ready(request: Request, viewer: Viewer) -> tuple[list[dict[str, Any]], bool]:
    """What the chosen person asked for that arrived and they have not begun, as cards, and
    whether none was left out, as ``ready_cards`` says."""
    here = cache(lambda: frozenset(repo.people(get_db(), viewer.tv.id)))
    raws, whole = ready_cards(get_db(), viewer.username)
    cards = (_asked_card(request, viewer.tv, raw, here) for raw in raws)
    return [card for card in cards if card], whole


def _group(card: Mapping[str, Any]) -> str:
    """The heading a title that is not ready stands under."""
    download = card["download"]
    state = download["state"] if download else card["asked_state"]
    # One given up on that is searched again is said as looked for, so it is not "Not found".
    searched = download and (download.get("looking") or download.get("told") == "another")
    if state == "given_up" and not searched:
        return "gone"
    return "later" if state == "coming" else "way"


def _built(request: Request) -> titles.Built:
    """The list of downloads; one that says it is out of reach where it cannot be read."""
    try:
        return titles.built(get_db(), request.app.state.config.secret_key)
    # rationale: the cards are shown where how their titles stand cannot be told.
    except Exception:
        logger.warning("tv.app downloads unread", exc_info=True)
        return titles.Built(cast("DownloadsResponse", {}), outage="engine")


def _rows_of(
    built: titles.Built, raw: Mapping[str, Any], username: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The row of Downloads of the title of a card's *raw*, as a viewer is told it, and that of
    a copy to take the place of what is there."""
    ref = _TMDB_REF.fullmatch(str(raw.get("tmdb_ref") or raw.get("ref")))
    if ref is None:
        return None, None
    there = bool(raw.get("library_ref")) or str(raw.get("ref")).startswith(("movie-", "show-"))
    key = f"{ref[1]}-{ref[2]}"
    return title_now._rows(get_db(), built, key, username, there, admin=False)


def _coming_fields(
    request: Request, username: str
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """What a card on its way says beside itself, from its raw: its row of Downloads, and what
    stops downloads."""
    built = _built(request)
    outage, _stops = titles.stopped(built, admin=False)
    setup = setup_note(get_db(), "viewer") or ""

    def said(raw: Mapping[str, Any]) -> dict[str, Any]:
        item, copy = _rows_of(built, raw, username)
        return {"download": _download(item or copy), "outage": outage or None, "setup": setup}

    return said


def _found(
    request: Request, username: str, raws: Sequence[Mapping[str, Any]]
) -> tuple[titles.Built, Callable[[Mapping[str, Any]], dict[str, Any]]]:
    """(the list of downloads, what a found title says beside its card), for the *raws* found:
    how it stands, as its own page tells a viewer, whoever asked for it; the day one not out
    yet comes out; why one that is held cannot play; and whether it was evicted."""
    conn = get_db()
    built = _built(request)
    named = [m for raw in raws if (m := _TMDB_REF.fullmatch(str(raw.get("ref"))))]
    gone = {
        ("movie" if e.kind == "movie" else "tv", e.tmdb_id)
        for e in lib.evicted_titles(
            conn, lib.scanned_library_ids(conn), tmdb_ids=[int(m[2]) for m in named]
        )
    }

    def said(raw: Mapping[str, Any]) -> dict[str, Any]:
        told: dict[str, Any] = {"download": None, "key": None}
        if raw.get("release_date"):
            told["release_date"], told["comes"] = raw["release_date"], raw.get("comes")
            film = _TMDB_REF.fullmatch(str(raw.get("ref")))
            if film and film[1] == "movie":
                held = catalog.held_details("movie", int(film[2])) or {}
                if home := held.get("home_date"):
                    told["release_date"], told["at_home"] = home, True
                    told["comes"] = card_words.date_words("movie", home, at_home=True)
        # Held, and not listed by Plex: the web's card of it says why.
        says = raw.get("download_says")
        if says and raw.get("download_state") in (ACTION_IN_LIBRARY, ACTION_PARTIAL):
            told["unplayed"] = card_words.as_told(says, admin=False)
        ref = _TMDB_REF.fullmatch(str(raw.get("tmdb_ref") or raw.get("ref")))
        if ref is None:
            return told
        kind, number = ref[1], int(ref[2])
        told["key"] = f"{kind}-{number}"
        there = bool(raw.get("library_ref")) or str(raw.get("ref")).startswith(("movie-", "show-"))
        told["download"] = _download(_rows_of(built, raw, username)[0])
        if not there and (kind, number) in gone:
            told["evicted"] = True
        return told

    return built, said


# ── rows ──


def _continue(request: Request, username: str) -> list[dict[str, Any]]:
    conn = get_db()
    libraries = lib.scanned_library_ids(conn)
    plex = pages._OptionalPlex(request, conn, None if plex_is_configured(conn) else "not_set_up")
    films = {m.key: m for m in lib.library_movies(conn, libraries)}
    shows = {s.key: s for s in lib.library_shows(conn, libraries)}
    marks = seen_titles.person_marks(conn, username)
    cards, _banner = pages._continue_watching(conn, username, plex, films, shows, marks)
    return cards


def _row_page(
    request: Request, username: str, kind: str, after: str
) -> tuple[Response | None, list[dict[str, Any]], str | None]:
    """(the twin's refusal, or its cards and where they end) of the row *kind*."""
    if kind == "next":
        answer = api_watch_next(request, type="all", cursor=after or None, username=username)
        body = _body(answer)
        items = body.get("items", []) if answer.status_code == 200 else []
        return (
            None if answer.status_code == 200 else answer,
            items,
            body.get("cursor") if items else None,
        )
    answer = api_watch_library_row(request, kind, after=after, username=username)
    if answer.status_code != 200:
        return answer, [], None
    body = _body(answer)
    return None, body.get("items", []), body.get("next")


def _in_flight(key: tuple[str, str]) -> Future[tuple[Any, str | None]] | None:
    """The row *key* if it is being made now, else None."""
    with _MAKING_LOCK:
        running = _MAKING.get(key)
    return running if running is not None and not running.done() else None


def _making(key: tuple[str, str], make: Callable[[], Any]) -> Future[tuple[Any, str | None]]:
    """The row *key* being made: the one still running for it, or one begun now."""
    with _MAKING_LOCK:
        running = _MAKING.get(key)
        if running is not None and not running.done():
            return running
        future: Future[tuple[Any, str | None]] = _HOME_ROWS.submit(make)
        _MAKING[key] = future

    def forget(done: Future[tuple[Any, str | None]]) -> None:
        with _MAKING_LOCK:
            if _MAKING.get(key) is done:
                del _MAKING[key]

    future.add_done_callback(forget)
    return future


def _rows(request: Request, username: str) -> list[tuple[str, str, Callable[[], Any]]]:
    """Home's rows, in order: (id, title, what makes its cards and where they end)."""

    def continuing() -> tuple[list[dict[str, Any]], None]:
        return _continue(request, username), None

    def downloads() -> tuple[list[dict[str, Any]] | None, None]:
        # None while the list cannot be made yet, which is not an empty one.
        answer = api_downloads_strip(request, username=username)
        return (_body(answer).get("items", []) if answer.status_code == 200 else None), None

    def recommended() -> tuple[list[dict[str, Any]], None]:
        # Home shows no New, so its reads leave the picks new for the next web visit.
        answer = api_watch_recommended(
            request, batch=None, start=None, username=username, seen=False
        )
        return (_body(answer).get("items", []) if answer.status_code == 200 else []), None

    def paged(kind: str) -> Callable[[], tuple[list[dict[str, Any]], str | None]]:
        def page() -> tuple[list[dict[str, Any]], str | None]:
            _refusal, items, after = _row_page(request, username, kind, "")
            return items, after

        return page

    return [
        ("continue", "Continue watching", continuing),
        ("downloads", "Downloads", downloads),
        ("recent", _LIBRARY_ROWS["recent"], paged("recent")),
        ("next", "Watch next", paged("next")),
        ("recommended", "Recommended", recommended),
        *((kind, title, paged(kind)) for kind, title in _LIBRARY_ROWS.items() if kind != "recent"),
    ]


@router.get("/api/tv/device/app/home")
def app_home(request: Request, viewer: _ReadsViewer) -> Response:
    """Home's rows in one answer, made side by side. A row that fails or is empty is left out;
    one not made within ``_ROW_DEADLINE_S``, or that cannot be made yet, is sent empty and
    ``pending``, for the TV to fetch from app/row. Home never fails or waits for one."""
    if isinstance(viewer, Response):
        return viewer
    made = _rows(request, viewer.username)
    futures = [_making((viewer.username, row_id), make) for row_id, _, make in made]
    # The strip is read once for every row, and waited on no longer than a row is.
    held_future = _making((viewer.username, "strip"), lambda: (_strip_held(request), None))
    wait([*futures, held_future], timeout=_ROW_DEADLINE_S)
    strip_held: Held = {}
    if held_future.done() and not held_future.cancelled() and held_future.exception() is None:
        strip_held = held_future.result()[0]
    rows: list[dict[str, Any]] = []
    for (row_id, title, _make), future in zip(made, futures, strict=True):
        # A late row is not waited for: one still queued is dropped, one begun ends on its own.
        empty: dict[str, Any] = {"id": row_id, "title": title, "items": [], "after": None}
        pending = {**empty, "pending": True}
        if future.cancel() or not future.done():
            logger.warning("tv.app.home row=%s late", row_id)
            rows.append(pending)
            continue
        try:
            raws, after = future.result()
            if raws is None:
                rows.append(pending)
                continue
            items = _cards(request, viewer.tv, raws, strip_held, row=row_id)
        except Exception:
            logger.warning("tv.app.home row=%s failed", row_id, exc_info=True)
            continue
        if items:
            rows.append({"id": row_id, "title": title, "items": items, "after": after})
    hero = next((row["items"][0] for row in rows if row["items"]), None)
    # Asked here, not of the pool: it reads the database alone, and no row then waits on it.
    ready: int | None = None
    whole = True
    try:
        cards, whole = ready_cards(get_db(), viewer.username)
        ready = len(cards)
    except Exception:
        logger.warning("tv.app.home ready failed", exc_info=True)
    return respond_ok({"rows": rows, "hero": hero, "ready": ready, "ready_complete": whole})


@router.get("/api/tv/device/app/asked")
def app_asked(request: Request, viewer: _ReadsViewer) -> Response:
    """What the chosen person asked for, under Ready to watch, On the way, Not out yet and Not
    found. Always as a viewer is told it, an admin too."""
    if isinstance(viewer, Response):
        return viewer
    answer = api_watch_asked(request, username=viewer.username)
    if answer.status_code != 200:
        return _relay(request, viewer, answer)
    asked = _body(answer)
    listed = titles.answer(
        get_db(), request.app.state.config.secret_key, viewer.username, admin=False
    )
    # What arrived is told by the row of what was asked for, which keeps it until it is played.
    rows = {
        row["key"]: row
        for row in cast("list[Mapping[str, Any]]", listed["items"])
        if row["group"] != "ready"
    }
    order = {key: place for place, key in enumerate(rows)}
    here = cache(lambda: frozenset(repo.people(get_db(), viewer.tv.id)))
    ready, whole = _ready(request, viewer)
    for card in ready:
        card["download"] = _download(rows.pop(card["key"], None))
    shown = {card["key"] for card in ready}
    others: list[dict[str, Any]] = []
    listed_keys = {raw["key"] for raw in asked["items"]} | shown
    owed = [raw for raw in owed_cards(get_db(), viewer.username) if raw["key"] not in listed_keys]
    for raw in [*asked["items"], *owed]:
        row = rows.pop(raw["key"], None)
        if raw["state"] == "ready":
            # One already begun is here only while more of it comes.
            if row is None or raw["key"] in shown:
                continue
            raw = {**raw, "state": "downloading"}
        if other := _asked_card(request, viewer.tv, raw, here):
            others.append({**other, "download": _download(row)})
    for unasked in rows.values():
        if other := _row_card(request, viewer.tv, unasked, here):
            others.append({**other, "download": _download(unasked)})
    others.sort(key=lambda card: order.get(card["key"], len(order)))
    groups: dict[str, list[dict[str, Any]]] = {"way": [], "later": [], "gone": []}
    for card in others:
        groups[_group(card)].append(card)
    return respond_ok(
        {
            "ready": ready,
            **groups,
            "outage": listed["outage"],
            "stops": listed["stops"],
            "setup": listed["setup"],
            "complete": asked["complete"] and whole,
            # False where shows that are ready were left out, so the TV keeps those it lists,
            # and lowers no count by this answer: so in app/home and app/arrived too.
            "ready_complete": whole,
        }
    )


@router.get("/api/tv/device/app/arrived")
def app_arrived(request: Request, viewer: _ReadsViewer) -> Response:
    """What is ready, for the TV to ask every half minute and say what is new in it: from the
    database and the engine's memory alone."""
    if isinstance(viewer, Response):
        return viewer
    ready, whole = _ready(request, viewer)
    return respond_ok({"ready": ready, "ready_complete": whole})


@router.get("/api/tv/device/app/row/{kind}")
def app_row(request: Request, kind: str, viewer: _ReadsViewer, after: str = "") -> Response:
    """A row of Home: the cards past *after* of one that pages, or the whole of one that does not,
    as Home sent it pending; ``pending`` again where it still cannot be made."""
    if isinstance(viewer, Response):
        return viewer
    if kind != "next" and kind not in _LIBRARY_ROWS:
        whole = {row_id: make for row_id, _, make in _rows(request, viewer.username)}.get(kind)
        if whole is None:
            return respond_err("not_found", status=404)
        # A row Home sent pending is still being made: wait on that one, never begin it again.
        running = _in_flight((viewer.username, kind))
        raws = None
        if running is not None:
            try:
                raws, _end = running.result()
            except Exception:
                # Home dropped it, still queued, after it was found here, or it failed.
                logger.info("tv.app.row row=%s made again", kind, exc_info=True)
        if raws is None:
            raws, _end = whole()
        if raws is None:
            return respond_ok({"items": [], "after": None, "pending": True})
        return respond_ok({"items": _cards(request, viewer.tv, raws, row=kind), "after": None})
    running = None if after else _in_flight((viewer.username, kind))
    if running is not None:
        # Home may drop it, still queued, after it was found here, or it may fail: it is then
        # made here.
        try:
            raws, end = running.result()
        except Exception:
            logger.info("tv.app.row row=%s made again", kind, exc_info=True)
        else:
            return respond_ok({"items": _cards(request, viewer.tv, raws), "after": end})
    refusal, raws, end = _row_page(request, viewer.username, kind, after)
    if refusal is not None:
        return _relay(request, viewer, refusal)
    return respond_ok({"items": _cards(request, viewer.tv, raws), "after": end})


@router.get("/api/tv/device/app/search")
def app_search(request: Request, viewer: _ReadsViewer, q: str = "", only: str = "") -> Response:
    """The library's titles for *q*, then TMDB's others once *q* is long enough; with *only*
    "library", never TMDB's, as the TV asks on every key."""
    if isinstance(viewer, Response):
        return viewer
    term = q.strip()[:_MAX_QUERY]
    found = _body(api_watch_search(q=term, username=viewer.username))["items"]
    held: list[Any] = []
    others: list[Any] = []
    failed: dict[str, bool] = {}
    if len(term) >= _TMDB_MIN_CHARS and only != "library":
        answer = api_watch_search_tmdb(request, q=term, username=viewer.username)
        if answer.status_code == 200:
            body = _body(answer)
            held, others = body.get("held", []), body.get("items", [])
        else:
            # Said, so that the TV does not tell a failed search from one that found nothing.
            failed = {"elsewhere_failed": True}
    mine = _on_its_way(found) + _on_its_way(held)
    built, said = _found(request, viewer.username, [*mine, *others])
    strip_held = _strip_held(request)
    outage, stops = titles.stopped(built, admin=False)
    return respond_ok(
        {
            "library": _cards(request, viewer.tv, mine, strip_held, said),
            "elsewhere": _cards(request, viewer.tv, others, strip_held, said),
            "outage": outage or None,
            "stops": stops,
            "setup": setup_note(get_db(), "viewer") or "",
            **failed,
        }
    )


def _asked(request: Request, viewer: Viewer, answer: Response) -> Response:
    """An AI answer as the TV is given it: its titles the library holds, and the others, as
    cards."""
    body = _body(answer)
    groups = {
        group: [raw for raw in body[group] if isinstance(raw, dict)]
        for group in ("owned", "others")
        if isinstance(body, dict) and isinstance(body.get(group), list)
    }
    found = {}
    if groups:
        _built, said = _found(request, viewer.username, [r for g in groups.values() for r in g])
        found = {
            name: _cards(request, viewer.tv, raws, found_fields=said)
            for name, raws in groups.items()
        }
    return _relay(request, viewer, answer, **found)


@router.post("/api/tv/device/app/ask")
def app_ask(
    request: Request,
    viewer: _ReadsViewer,
    body: Annotated[assist._AskBody, Depends(_read(assist._AskBody))],
) -> Response:
    """Titles for a question asked of the AI, where it is set up: at once, or a run to poll."""
    if isinstance(viewer, Response):
        return viewer
    return _asked(request, viewer, assist.api_ask(body, request, username=viewer.username))


@router.get("/api/tv/device/app/ask/{run_id}")
def app_ask_run(request: Request, run_id: RowId, viewer: _ReadsViewer) -> Response:
    if isinstance(viewer, Response):
        return viewer
    return _asked(request, viewer, assist.api_run(run_id, request, username=viewer.username))


@router.get("/api/tv/device/app/title/{ref}")
def app_title(request: Request, ref: str, viewer: _ReadsViewer) -> Response:
    if isinstance(viewer, Response):
        return viewer
    answer = api_watch_title(ref, request, username=viewer.username)
    if answer.status_code != 200:
        return _relay(request, viewer, answer)
    body = _body(answer)
    # An admin is told what holds a title up, as on Watch.
    extra: dict[str, Any] = {"admin": get_user_role(get_db(), viewer.username) == "admin"}
    kind, _, key = ref.partition("-")
    if kind in ("movie", "show") and not body.get("backdrop_url"):
        # With no TMDB backdrop, Plex's own: the Watch page's banner shows it too.
        extra["backdrop_url"] = _art(request, viewer.tv, key, _scale(request))
    # A film's own poster stands larger than the cards under it.
    if body.get("kind") == "movie" and isinstance(poster := body.get("poster_url"), str):
        extra["poster_url"] = _picture(
            request, viewer.tv, poster, named=True, drawn=_FILM_POSTER_WIDTH, scale=_scale(request)
        )
    if "now" in body:
        extra["now"] = _with_stop(request, viewer, body["now"])
    return _relay(request, viewer, answer, **extra)


def _with_stop(request: Request, viewer: Viewer, now: dict[str, Any]) -> dict[str, Any]:
    """*now* with ``stop``: the key app/stop takes back, while something this person asked for is
    on its way; else None."""
    key: str | None = (now.get("item") or {}).get("key")
    if key is not None and not withdraw.offered(
        get_db(), request.app.state.config.secret_key, viewer.username, key
    ):
        key = None
    return {**now, "stop": key}


@router.get("/api/tv/device/app/title/{ref}/now")
def app_title_now(request: Request, ref: str, viewer: _ReadsViewer) -> Response:
    """How the title stands, for the screen to read again while it may change."""
    if isinstance(viewer, Response):
        return viewer
    answer = api_watch_title_now(ref, request, username=viewer.username)
    body = _body(answer)
    extra = _with_stop(request, viewer, body) if "seasons" in body else {}
    return _relay(request, viewer, answer, **extra)


@router.get("/api/tv/device/app/title/{ref}/season/{number}")
def app_title_season(request: Request, ref: str, number: int, viewer: _ReadsViewer) -> Response:
    if isinstance(viewer, Response):
        return viewer
    answer = api_watch_title_season(ref, number, request, username=viewer.username)
    return _relay(request, viewer, answer)


@router.get("/api/tv/device/app/person/{person_id}")
def app_person(request: Request, person_id: str, viewer: _ReadsViewer) -> Response:
    if isinstance(viewer, Response):
        return viewer
    answer = api_watch_person(person_id, request, page=1, username=viewer.username)
    return _relay(request, viewer, answer)


@router.post("/api/tv/device/app/keep")
def app_keep(
    request: Request, viewer: _KeepsViewer, body: Annotated[_Keep, Depends(_read(_Keep))]
) -> Response:
    """Refuse a Keep in words, as Watch does: nothing leaves on a date, so nothing is kept."""
    if isinstance(viewer, Response):
        return viewer
    return _relay(request, viewer, api_watch_keep(body, username=viewer.username))


@router.post("/api/tv/device/app/unkeep")
def app_unkeep(
    request: Request, viewer: _KeepsViewer, body: Annotated[_Unkeep, Depends(_read(_Unkeep))]
) -> Response:
    """Refuse the Undo of a Keep in words, as Watch does."""
    if isinstance(viewer, Response):
        return viewer
    return _relay(request, viewer, api_watch_unkeep(body, username=viewer.username))


def _outcome(body: _DownloadRequest, answer: Response) -> str:
    """What became of a request: queued, already_asked, already_downloading, season_leaving,
    over_quota or refused."""
    told = _body(answer)
    seasons = told.get("seasons") if isinstance(told, dict) else None
    results = {s.get("result") for s in seasons or () if isinstance(s, dict)}
    # A 200 for a title somebody else's ask has on its way is told as the 409s below are.
    joined = isinstance(told, dict) and told.get("joined")
    if answer.status_code < 400 and not joined:
        # A show's answer is a 200 when some season is here or on its way, though none is new.
        return "already_asked" if results and not results & {"asked", "unrecorded"} else "queued"
    if answer.status_code == 409 and "leaving" in results:
        return "season_leaving"
    if answer.status_code == 409 or joined:
        view = catalog.download_view()
        kind = "movie" if body.media_type == "movie" else "show"
        state, _pct = view.state(kind, body.tmdb_id)
        # One waiting its turn reads Queued on Watch, but the TV says it is on its way.
        if (
            state == "queued"
            and isinstance(view, catalog.EngineView)
            and view.waits_its_turn(kind, body.tmdb_id)
        ):
            state = "downloading"
        coming = state in ("downloading", ACTION_WAITING_FOR_SPACE)
        return "already_downloading" if coming else "already_asked"
    if answer.status_code == 429:
        return "already_asked" if _body(answer).get("duplicate") else "over_quota"
    return "refused"


@router.post("/api/tv/device/app/request")
def app_request(
    request: Request,
    viewer: _RequestsViewer,
    body: Annotated[_DownloadRequest, Depends(_read(_DownloadRequest))],
) -> Response:
    """Ask for a title to be downloaded, within the person's own limits."""
    if isinstance(viewer, Response):
        return viewer
    answer = api_download(body, request, username=viewer.username)
    outcome = _outcome(body, answer)
    if outcome == "queued":
        tv_viewer.audit(
            request,
            viewer,
            "request",
            title=body.title,
            tmdb_id=body.tmdb_id,
            media_type=body.media_type,
        )
    return _relay(request, viewer, answer, outcome=outcome)


@router.post("/api/tv/device/app/stop")
def app_stop(
    request: Request, viewer: _RequestsViewer, body: Annotated[_Stop, Depends(_read(_Stop))]
) -> Response:
    """Take back the person's own request of a title; it goes on where somebody else wants it."""
    if isinstance(viewer, Response):
        return viewer
    secret_key = request.app.state.config.secret_key
    try:
        with _PRESS_LOCK:
            # The web forgets a request of what has arrived too; the TV offers no Stop of it.
            if not withdraw.offered(get_db(), secret_key, viewer.username, body.key):
                return respond_err("gone", status=404, message="It can no longer be stopped.")
            outcome = withdraw.withdraw(get_db(), secret_key, viewer.username, body.key)
    except jobs.JobError as exc:
        status = {"gone": 404, "unavailable": 503, "failed": 502}.get(exc.code, 409)
        return respond_err(exc.code, status=status, message=exc.message)
    tv_viewer.audit(request, viewer, "stop", key=body.key, outcome=outcome)
    return respond_ok({"outcome": outcome})


@router.post("/api/tv/device/app/redownload")
def app_redownload(
    request: Request,
    viewer: _RequestsViewer,
    body: Annotated[_RedownloadRequest, Depends(_read(_RedownloadRequest))],
) -> Response:
    """Download again a film evicted for room, as anyone may on Watch; an admin, anything deleted."""
    if isinstance(viewer, Response):
        return viewer
    answer = api_media_redownload(request, body, username=viewer.username)
    if answer.status_code == 200 and _body(answer).get("ok") is not False:
        tv_viewer.audit(request, viewer, "redownload", title=body.title, tmdb_id=body.tmdb_id)
    return _relay(request, viewer, answer)


@router.post("/api/tv/device/app/another-copy/{rating_key}")
def app_another_copy(
    request: Request,
    rating_key: str,
    viewer: _RequestsViewer,
    body: Annotated[_Ask, Depends(_read(_Ask))],
) -> Response:
    """Swap the file of a title that cannot play for a copy that plays, as the person may on
    Watch."""
    if isinstance(viewer, Response):
        return viewer
    answer = get_another_copy(request, rating_key, body, username=viewer.username)
    told = _body(answer)
    if answer.status_code == 200:
        outcome = str(told.get("step"))
    else:
        outcome = "rate_limited" if answer.status_code == 429 else told.get("error") or "refused"
    tv_viewer.audit(request, viewer, "another_copy", rating_key=rating_key, outcome=outcome)
    return _relay(request, viewer, answer)


@router.get("/api/tv/device/app/another-copy/{rating_key}")
def app_another_copy_state(request: Request, rating_key: str, viewer: _ReadsViewer) -> Response:
    """Where the swap of a title is, as the person may see it on Watch."""
    if isinstance(viewer, Response):
        return viewer
    answer = another_copy_state(request, rating_key, username=viewer.username)
    return _relay(request, viewer, answer)
