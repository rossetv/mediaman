"""Choosing a copy by hand: every copy on offer for a title, and the press that takes one."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import titles
from mediaman.domain.engine.api import (
    AlreadyComing,
    Choice,
    DailyLimitUsed,
    Engine,
    EngineError,
    EpisodeRef,
    Evicted,
    GrabRefused,
    NoRoom,
    QueueItem,
    QueueStatus,
    Release,
    ReleaseGone,
    SearchAgain,
    Title,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.tv.cast.tracks import LANGUAGES
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.downloads_act import _ITEM_ACTION_LIMITER
from mediaman.web.routes.watch.languages_api import _engine_or_refusal

logger = logging.getLogger(__name__)

router = APIRouter()

_KEY = re.compile(r"(movie|tv)-([1-9][0-9]{0,9})")
#: The most copies a look lists.
_MOST = 200
#: Only looks that ask the indexers count: enough to go through every season of a long show, and
#: an end to a page that asks by itself.
_LOOK_LIMITER = RateLimiter(max_attempts=40, window_seconds=60, max_per_day=600, key="actor")

_Number = Annotated[int | None, Query(ge=0, le=100_000)]


class ChooseBody(BaseModel):
    id: str = Field(max_length=64)
    season: int | None = Field(None, ge=0, le=100_000)
    episode: int | None = Field(None, ge=0, le=100_000)


@router.get("/api/downloads/{key}/copies")
def copies(
    request: Request,
    key: str,
    season: _Number = None,
    episode: _Number = None,
    again: bool = False,
    admin: str = Depends(get_current_admin),
) -> Response:
    """Every copy on offer for the film, season or episode, with why each is not taken: what was
    found a moment ago as it stands now, or with *again* a new search. Changes nothing."""
    found = _asked(key, season, episode)
    if isinstance(found, Response):
        return found
    engine, title_key, title = found
    try:
        queue = [q for q in engine.queue() if q.key == title_key and _is_of(q, season, episode)]
        coming = [q for q in queue if q.status is not QueueStatus.SEARCHING]
        offers = None if again else engine.known_offers(title_key, season, episode)
        # That there is none is no longer so once one is on its way.
        if offers is None or (coming and not offers.releases):
            if not _LOOK_LIMITER.check(admin):
                return _throttled(_LOOK_LIMITER.retry_after(admin), refusal(_LOOK_LIMITER, admin))
            offers = engine.offers(title_key, season, episode)
    except DailyLimitUsed as exc:
        midnight = now_utc().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        return respond_err("day_used", status=503, message=str(exc), again_at=midnight.isoformat())
    except UnknownTitle:
        return _not_tracked()
    except Exception as exc:
        # rationale: a traceback may hold an indexer's address with its key; only the type is logged
        logger.warning("downloads.copies_failed key=%r error=%s", key, type(exc).__name__)
        said = "No search source answered. Try again in a few minutes."
        return respond_err("no_answer", status=503, message=said)
    looks = [q.next_search_at for q in queue if q.next_search_at is not None]
    # Those that fit first, and those that can't be chosen last, so that they are what is left
    # out of a long list; each part keeps the engine's order, best first.
    releases = sorted(offers.releases, key=lambda r: (bool(r.rejections), not r.can_choose))
    refs = {q.release_name: q.ref for q in coming}
    return respond_ok(
        {
            "title": title.name,
            "year": title.year,
            "kind": "film" if title_key.kind == "movie" else "show",
            "season": season,
            "episode": episode,
            "next_look": min(looks).isoformat() if looks else None,
            "coming": [
                {"release": q.release_name, "ref": q.ref, "waits_for_room": q.unfetched}
                for q in coming
            ],
            "unheard": [{"name": u.name, "why": u.why} for u in offers.unheard],
            "left_out": max(len(releases) - _MOST, 0),
            "copies": [
                {**_shown(r, refs.pop(r.name, None)), **_taken(title_key, r)}
                for r in releases[:_MOST]
            ],
        }
    )


@router.post("/api/downloads/{key}/copies")
def choose_copy(
    request: Request, key: str, body: ChooseBody, admin: str = Depends(get_current_admin)
) -> Response:
    """Fetch the copy chosen; the answer is the Downloads list as it then is."""
    if not _ITEM_ACTION_LIMITER.check(admin):
        return _throttled(
            _ITEM_ACTION_LIMITER.retry_after(admin), refusal(_ITEM_ACTION_LIMITER, admin)
        )
    found = _asked(key, body.season, body.episode)
    if isinstance(found, Response):
        return found
    engine, title_key, _title = found
    try:
        choice = engine.choose(title_key, body.id, body.season, body.episode, by=admin)
    except AlreadyComing as exc:
        return respond_err(
            "already_coming", status=409, message=str(exc), release=exc.release, ref=exc.ref
        )
    except NoRoom as exc:
        return respond_err("no_room", status=409, message=str(exc))
    except GrabRefused as exc:
        return respond_err("cannot_choose", status=409, message=_sentence(str(exc)))
    except SearchAgain as exc:
        return respond_err("search_again", status=409, message=str(exc))
    except ReleaseGone:
        said = "No source has that copy any more. Search again."
        return respond_err("gone", status=409, message=said)
    except Evicted:
        said = "It was removed from the library. Ask for it again first."
        return respond_err("removed", status=409, message=said)
    except UnknownTitle:
        return _not_tracked()
    except EngineError as exc:
        return respond_err("unavailable", status=503, message=_sentence(str(exc)))
    except Exception as exc:
        # rationale: a traceback may hold an indexer's address with its key; only the type is logged
        logger.error("downloads.choose_failed key=%r error=%s", key, type(exc).__name__)
        said = "The copy couldn’t be fetched. Try again in a few minutes."
        return respond_err("unavailable", status=503, message=said)
    logger.info("downloads.copy_chosen key=%r by=%r", key, admin)
    titles.forget_built()
    conn = get_db()
    listed = titles.answer(conn, request.app.state.config.secret_key, admin, admin=True)
    chosen = {
        "release": choice.release,
        "ref": choice.ref,
        "waits_for_room": choice.waits_for_room,
        **_taken(title_key, choice),
    }
    return JSONResponse({**listed, "chosen": chosen})


def _asked(
    key: str, season: int | None, episode: int | None
) -> tuple[Engine, TitleKey, Title] | Response:
    """The engine and the title *key* asks of, else the refusal to send."""
    named = _KEY.fullmatch(key)
    # A film takes neither number; a show needs its season.
    if named is None or (
        (season is not None or episode is not None) if named[1] == "movie" else season is None
    ):
        said = "Name the season, and if you like the episode, of a show; neither for a film."
        return respond_err("bad_scope", status=422, message=said)
    conn: sqlite3.Connection = get_db()
    engine = _engine_or_refusal(conn)
    if isinstance(engine, Response):
        return engine
    title_key = TitleKey("movie" if named[1] == "movie" else "tv", int(named[2]))
    title = engine.title_for(title_key.kind, tmdb_id=title_key.tmdb_id)
    if title is None:
        return _not_tracked()
    if season is not None and not any(
        e.season == season and episode in (None, e.number)
        for e in engine.ids_of(title_key).episodes
    ):
        return _no_such_episode()
    return engine, title_key, title


def _throttled(retry_after: int, message: str) -> Response:
    return respond_err("too_many_requests", status=429, message=message, retry_after=retry_after)


def _not_tracked() -> Response:
    said = "mediaman doesn’t have this title. Press Get first."
    return respond_err("not_tracked", status=404, message=said)


def _no_such_episode() -> Response:
    said = "There is no such season or episode."
    return respond_err("no_such_episode", status=404, message=said)


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:].rstrip(".") + "."


def _is_of(item: QueueItem, season: int | None, episode: int | None) -> bool:
    return season is None or any(
        e.season == season and episode in (None, e.number) for e in item.episodes
    )


def _picture_and_source(name: str) -> tuple[str | None, str | None]:
    """In words, of the quality called *name*; each None where it is not known."""
    # Imported here: with the engine off none of it is loaded.
    from mediaman.domain.engine.release import quality as q

    found = next((v for v in vars(q).values() if isinstance(v, q.Quality) and v.name == name), None)
    if found is None:
        return None, None
    if found.always_rejected:
        source: str | None = "raw disc"
    elif found.source in q.CINEMA_SOURCES:
        source = "cinema recording"
    elif found.source is q.Source.BLURAY and found.modifier is q.Modifier.REMUX:
        source = "Blu-ray remux"
    else:
        source = {
            q.Source.TV: "TV broadcast",
            q.Source.WEBDL: "web download",
            q.Source.WEBRIP: "web rip",
            q.Source.BLURAY: "Blu-ray",
            q.Source.DVD: "DVD",
        }.get(found.source)
    return (f"{found.resolution}p" if found.resolution else None), source


def _episodes(of: tuple[EpisodeRef, ...]) -> list[dict[str, int]]:
    return [{"season": e.season, "number": e.number} for e in of]


def _taken(key: TitleKey, of: Release | Choice) -> dict[str, object]:
    """What choosing fetches, and replaces: of a film, only whether its file goes."""
    film = key.kind == "movie"
    return {
        "takes": _episodes(of.takes),
        "replaces": of.replaces_film if film else _episodes(of.replaces),
    }


def _shown(release: Release, ref: str | None) -> dict[str, object]:
    picture, source = _picture_and_source(release.quality)
    return {
        "id": release.id,
        "release": release.name,
        "picture": picture,
        "source": source,
        "dolby_vision": release.dolby_vision,
        "size_bytes": release.size_bytes or None,
        "age_days": None if release.age_unknown else release.age_days,
        "languages": [LANGUAGES[code] for code in release.languages if code in LANGUAGES],
        "indexer": release.indexer,
        "pack": release.season_pack,
        "episodes": _episodes(release.episodes),
        "ref": ref,
        "fits": not release.rejections,
        "why_not": [
            {"code": r.reason, "text": r.text, "short": r.short} for r in release.rejections
        ],
        "waits_for_room": release.waits_for_room,
        "can_choose": release.can_choose,
    }
