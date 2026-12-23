"""What the download engine does for one title, and how an admin changes it from the title page:
its quality profile, which seasons and episodes it fetches, the releases it refuses, its files,
and a search at once. A change answers with the title's card, as ``title_admin`` gives it.

Admins only. There only while the engine is on: off or in shadow every route answers 404, and
while the engine is still starting, 503.
"""

from __future__ import annotations

import posixpath
import sqlite3
from dataclasses import replace

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import requested
from mediaman.domain.downloads.titles import forget_built
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    MediaFile,
    Title,
    UnknownTitle,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.disks import disk_of_path, library_disks
from mediaman.domain.media_actions import jobs
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.time import now_utc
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
    """The title's files, or those of one season, as the engine holds them. ``arrived`` and
    ``from`` are of a file it downloaded; of any other it only knows when it was taken over."""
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
                    "file": posixpath.basename(f.path),
                    "arrived": f.imported_at.isoformat() if f.grabbed else None,
                    "from": f.indexer or None,
                    "disk": (disk := disks[posixpath.dirname(f.path)]),
                    # A disk is called by what its libraries hold, so one alone says it already.
                    "library": library if library != disk else None,
                }
                for f in sorted(files, key=lambda f: (f.episodes, f.path))
            ]
        }
    )


def _place(name: str, title: Title) -> tuple[int | None, list[int], str]:
    """The season and episodes a release's name says it holds, and its quality: None for a season
    it does not say, or for several, and no episodes for a whole season."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.release.parsed import parse_release
    from mediaman.domain.engine.release.quality import UNKNOWN

    kind = title.key.kind
    parsed = parse_release(name, kind, "anime" if title.anime else "standard")
    series = parsed.series
    quality = "" if parsed.quality == UNKNOWN else parsed.quality.name
    if series is None or series.unparsed or len(series.seasons) != 1:
        return None, [], quality
    if not series.episodes and not series.is_full_season:
        return None, [], quality
    return series.seasons[0], list(series.episodes), quality


@router.get("/api/watch/manage/{ref}/refused")
def manage_refused(ref: str, admin: str = Depends(get_current_admin)) -> Response:
    """The copies refused for the title because a download of them failed, newest first, each
    with what its name says it was for."""
    opened = _open(ref)
    if isinstance(opened, Response):
        return opened
    _conn, engine, title = opened
    try:
        refused = engine.blocklist(title.key)
    except UnknownTitle:
        return not_found()
    items = []
    for b in refused:
        season, episodes, quality = _place(b.release_name, title)
        items.append(
            {
                "id": b.id,
                "season": season,
                "episodes": episodes,
                "quality": quality,
                "why": b.reason or "The download failed",
                "at": b.blocked_at.isoformat(),
                "from": b.indexer or None,
                "release": b.release_name,
            }
        )
    return respond_ok({"items": items})


class _Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: None: the library's profile.
    profile_id: int | None


@router.post("/api/watch/manage/{ref}/profile")
def manage_profile(ref: str, body: _Profile, admin: str = Depends(get_current_admin)) -> Response:
    """Fetch the title, from now on, by this profile, or by its library's; what else its
    overrides say stays."""
    from mediaman.domain.engine import config_store

    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    if body.profile_id is not None:
        profile = config_store.get_profile(conn, body.profile_id)
        if profile is None or profile["kind"] != title.key.kind:
            return respond_err("unknown_profile", message="Those quality rules are not there.")
    try:
        engine.set_overrides(
            title.key, replace(title.overrides, quality_profile_id=body.profile_id)
        )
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
def manage_wanted(ref: str, body: _Wanted, admin: str = Depends(get_current_admin)) -> Response:
    """Fetch, or stop fetching, the title, a season or some episodes of one. Wanting what was
    deleted to free space fetches it again: this press is the person asking for it."""
    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    if body.episodes is not None and body.season is None:
        return respond_err("invalid", message="Episodes need their season.")
    pressed_at = now_utc()
    try:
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
        jobs.stopped_by_a_person(conn, engine, title.key, pressed_at)
    forget_built()
    return _answer(conn, ref, admin)


class _Unblock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: None: every blocked release of the title.
    ids: list[int] | None = None


@router.post("/api/watch/manage/{ref}/unblock")
def manage_unblock(ref: str, body: _Unblock, admin: str = Depends(get_current_admin)) -> Response:
    """Let a later search take these blocked releases again, or all of the title's."""
    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    conn, engine, title = opened
    try:
        engine.unblock(title.key, None if body.ids is None else frozenset(body.ids))
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    return _answer(conn, ref, admin)


class _Search(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: None: the whole film or show.
    season: int | None = None


@router.post("/api/watch/manage/{ref}/search")
def manage_search(
    ref: str, body: _Search | None = None, admin: str = Depends(get_current_admin)
) -> Response:
    """Search at once for what the title, or one season of it, is missing; ``searching`` is
    false when nothing is."""
    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    _conn, engine, title = opened
    try:
        season = body.season if body else None
        searching = engine.search_now(title.key, None if season is None else frozenset({season}))
    except ValueError:
        return respond_err("invalid", message="This title has no such season.")
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    forget_built()
    return respond_ok({"searching": searching})


__all__ = ["router"]
