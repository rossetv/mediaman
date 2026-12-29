"""What the download engine does for one title, and how an admin changes it from the title page:
its quality profile, which seasons and episodes it fetches, the releases it refuses, its files,
and a search at once. A change answers with the title's card, as ``title_admin`` gives it.

Admins only. There only while the engine is on: off every route answers 404, and
while the engine is still starting, 503.
"""

from __future__ import annotations

import posixpath
import sqlite3
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import cancelled, requested
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    MediaFile,
    Title,
    TitleKey,
    TitleState,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.disks import disk_of_path, library_disks
from mediaman.domain.media_actions import jobs, taken_back
from mediaman.domain.media_actions.requests import ASKING_OFF, may_ask
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
from mediaman.web.middleware.admin_touch import touch_refusal
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import not_found, rate_limited, respond_err, respond_ok
from mediaman.web.routes.watch.title_admin import card_of, tracked_title

router = APIRouter()

#: What a library is called by the kind of title it holds: only Plex knows the name it has there.
LIBRARY_KINDS = {"movie": "Films", "tv": "TV", "anime": "Anime"}
# A search at once asks every indexer.
_WRITE_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, key="actor")


def _engine() -> Engine | Response:
    if engine_mode() != "on":
        return not_found()
    try:
        return current.engine()
    except EngineUnavailable as exc:
        return respond_err("engine_starting", status=503, message=str(exc))


def _open(ref: str) -> tuple[sqlite3.Connection, Engine, Title] | Response:
    """The connection, engine and title a route acts on, or the refusal to answer with."""
    engine = _engine()
    if isinstance(engine, Response):
        return engine
    conn = get_db()
    title = tracked_title(conn, engine, ref)
    if title is None:
        return not_found()
    return conn, engine, title


def _answer(conn: sqlite3.Connection, ref: str, admin: str) -> Response:
    """The title's card as it now is."""
    card = card_of(conn, ref, admin)
    return not_found() if card is None else respond_ok(card)


def _write(admin: str, ref: str) -> tuple[sqlite3.Connection, Engine, Title] | Response:
    if not _WRITE_LIMITER.check(admin):
        return rate_limited(refusal(_WRITE_LIMITER, admin))
    opened = _open(ref)
    if isinstance(opened, Response):
        return opened
    # The engine writes on this thread's connection, in a transaction of its own.
    if opened[0].in_transaction:
        opened[0].commit()
    return opened


def _disk_names(conn: sqlite3.Connection, files: tuple[MediaFile, ...]) -> dict[str, str | None]:
    """By folder of *files*, what the disk it is on is called, as everywhere else."""
    folders = {posixpath.dirname(f.path) for f in files}
    disks = library_disks(conn) if folders else []
    on = {folder: disk_of_path(folder, disks) for folder in folders}
    return {folder: disk.name if disk else None for folder, disk in on.items()}


@router.get("/api/watch/manage/{ref}/files")
def manage_files(
    ref: str, season: int | None = None, admin: str = Depends(get_current_admin)
) -> Response:
    """The title's files, or those of one season, as the engine holds them."""
    opened = _open(ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    try:
        files = engine.files_of(title.key, season)
    except UnknownTitle:
        return not_found()
    except ValueError:
        files = ()  # a season only the library has
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.config_store import list_library_settings

    disks = _disk_names(conn, files)
    library = next(
        (
            LIBRARY_KINDS[s["kind"]]
            for s in list_library_settings(conn)
            if s["plex_library_id"] == title.library_id
        ),
        None,
    )
    return respond_ok(
        {
            "files": [
                {
                    "season": f.episodes[0].season if f.episodes else None,
                    "episodes": [e.number for e in f.episodes],
                    "quality": f.quality,
                    "bytes": f.size_bytes,
                    "disk": (disk := disks[posixpath.dirname(f.path)]),
                    # A disk is called by what its libraries hold, so one alone says it already.
                    "library": library if library != disk else None,
                }
                for f in sorted(files, key=lambda f: (f.episodes, f.path))
            ]
        }
    )


class _Laid(BaseModel):
    """What a title's overrides say, all of it."""

    model_config = ConfigDict(extra="forbid")

    refused_terms: list[Annotated[str, Field(max_length=100)]] = Field(
        default_factory=list, max_length=100
    )
    dolby_vision_allowed: bool | None = None


class _Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: None: the library's profile.
    profile_id: int | None
    #: None: what its overrides say stays.
    overrides: _Laid | None = None


@router.post("/api/watch/manage/{ref}/profile")
def manage_profile(ref: str, body: _Profile, admin: str = Depends(get_current_admin)) -> Response:
    """Fetch the title, from now on, by this profile, or by its library's; what else its
    overrides say stays unless it is given."""
    from mediaman.domain.engine import config_store

    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    if body.profile_id is not None:
        profile = config_store.get_profile(conn, body.profile_id)
        if profile is None or profile["kind"] != title.key.kind:
            return respond_err("unknown_profile", message="Those quality rules are not there.")
    overrides = replace(title.overrides, quality_profile_id=body.profile_id)
    if body.overrides is not None:
        overrides = replace(
            overrides,
            refused_terms=tuple(body.overrides.refused_terms),
            dolby_vision_allowed=body.overrides.dolby_vision_allowed,
        )
    try:
        engine.set_overrides(title.key, overrides)
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    return _answer(conn, ref, admin)


class _Wanted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wanted: bool
    #: None: the whole film or show.
    season: int | None = None
    #: Of *season*; None: the whole season.
    episodes: list[int] | None = None


@router.post("/api/watch/manage/{ref}/wanted")
def manage_wanted(
    ref: str, body: _Wanted, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    """Fetch, or stop fetching, the title, a season or some episodes of one. Wanting what was
    deleted to free space fetches it again: this press is the person asking for it, so the
    rule of who may ask stands here too."""
    # Switching off stops the download, so it asks as stopping one does.
    if not body.wanted and (refused := touch_refusal(request, admin)) is not None:
        return refused
    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    if body.episodes is not None and body.season is None:
        return respond_err("invalid", message="Episodes need their season.")

    def change() -> Response:
        return _change_wanted(conn, engine, title, ref, body, admin)

    if not body.wanted:
        return change()
    parts: taken_back.Parts = (
        taken_back.WHOLE
        if body.season is None
        else {body.season: None if body.episodes is None else frozenset(body.episodes)}
    )
    claim = may_ask(conn, admin, title.key.kind, title.key.tmdb_id, parts)
    if claim is None:
        return respond_err(
            "asking_off", status=403, message=ASKING_OFF, reason="asking_off", retry=False
        )
    return claim.settle(change, lambda answer: answer.status_code < 400)


def _switched_off(
    engine: Engine, key: TitleKey, state: TitleState | None, body: _Wanted
) -> taken_back.Parts:
    """What of the title a switch off is about to end: what was wanted until now."""
    if state is None:
        return {}
    if key.kind == "movie":
        return {} if state.status is TitleStatus.NOT_WANTED else taken_back.WHOLE
    wanted = {s.number: s for s in state.seasons if s.wanted}
    if body.season is None:
        every = {s.number for s in state.seasons if s.number}
        return taken_back.WHOLE if every and every <= wanted.keys() else dict.fromkeys(wanted)
    season = wanted.get(body.season)
    if season is None:
        return {}
    if body.episodes is None and not season.stopped:
        return {body.season: None}
    numbers = frozenset(e.episode.number for e in engine.episodes(key, body.season) if e.wanted)
    if body.episodes is not None:
        numbers &= frozenset(body.episodes)
    return {body.season: numbers} if numbers else {}


def _change_wanted(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title,
    ref: str,
    body: _Wanted,
    admin: str,
) -> Response:
    """manage_wanted, once the press is allowed."""
    pressed_at = now_utc()
    try:
        state = engine.states([title.key]).get(title.key)
        wanted = [s.number for s in state.seasons if s.wanted] if state is not None else []
        off = {} if body.wanted else _switched_off(engine, title.key, state, body)
        if body.episodes is not None:
            assert body.season is not None  # checked above
            refs = frozenset(EpisodeRef(body.season, n) for n in body.episodes)
            engine.set_episodes_wanted(title.key, refs, body.wanted)
        else:
            seasons = None if body.season is None else frozenset({body.season})
            engine.set_wanted(title.key, body.wanted, seasons)
    except Evicted:
        return respond_err(
            "evicted",
            status=409,
            message="That season was deleted to free space. Download the whole season again first.",
        )
    except ValueError:
        return respond_err("invalid", message="This title has no such season or episode.")
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    if body.wanted:
        named = None if body.season is None else frozenset({body.season})
        requested.disclaim(conn, title.key.kind, title.key.tmdb_id, named)
    else:
        taken_back.note(admin, title.key.kind, title.key.tmdb_id, off)
        stopped = wanted if body.season is None else [body.season]
        jobs.stopped_by_a_person(conn, engine, title.key, pressed_at, admin, stopped)
        # Only what was still to come is cancelled: switching off what is all here is not.
        if title.key.kind == "movie":
            if state is not None and state.status not in (
                TitleStatus.IN_LIBRARY,
                TitleStatus.NOT_WANTED,
            ):
                cancelled.note(conn, engine, title.key, admin)
        elif state is not None:
            short = {s.number for s in state.seasons if s.wanted and s.with_file < s.episodes}
            if of := short & set(stopped):
                cancelled.note(conn, engine, title.key, admin, of)
    forget_built()
    return _answer(conn, ref, admin)


__all__ = ["router"]
