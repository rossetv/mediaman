"""What the download engine does for one title, and how an admin changes it from the title page:
its quality profile, which seasons and episodes it fetches, the releases it refuses, its files,
and a search at once.

Admins only. There only while the engine is on: off or in shadow every route answers 404, and
while the engine is still starting, 503.
"""

from __future__ import annotations

import posixpath
import sqlite3
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.downloads import requested
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    Title,
    UnknownTitle,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter
from mediaman.shared.format import format_bytes
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.responses import not_found, rate_limited, respond_err, respond_ok
from mediaman.web.routes.watch.catalog_api import REF_RE

router = APIRouter()

# A search at once asks every indexer.
_WRITE_LIMITER = RateLimiter(max_attempts=30, window_seconds=60, key="actor")


def _engine() -> Engine | Response:
    if engine_mode() != "on":
        return not_found()
    try:
        return current.engine()
    except EngineUnavailable as exc:
        return respond_err("engine_starting", status=503, message=str(exc))


def _title(conn: sqlite3.Connection, engine: Engine, ref: str) -> Title | None:
    """The tracked title the page's *ref* is: a library film or show by its ids and folder,
    or a catalog title by its TMDB id."""
    if not REF_RE.fullmatch(ref):
        return None
    kind, _, rest = ref.partition("-")
    if kind == "tmdb":
        which, _, tmdb = rest.partition("-")
        return engine.title_for("movie" if which == "movie" else "tv", tmdb_id=int(tmdb))
    if kind == "movie":
        row = conn.execute(
            "SELECT tmdb_id, NULL AS tvdb_id, file_path FROM media_items"
            " WHERE id = ? AND media_type = 'movie'",
            (rest,),
        ).fetchone()
    elif kind == "show":
        row = conn.execute(
            "SELECT tmdb_id, tvdb_id, file_path FROM media_items WHERE show_rating_key = ?"
            " ORDER BY season_number LIMIT 1",
            (rest,),
        ).fetchone()
    else:
        return None
    if row is None:
        return None
    return engine.title_for(
        "movie" if kind == "movie" else "tv",
        tmdb_id=row["tmdb_id"],
        tvdb_id=row["tvdb_id"],
        path=row["file_path"] or None,
    )


def _state(conn: sqlite3.Connection, engine: Engine, title: Title) -> dict[str, Any]:
    from mediaman.domain.engine import config_store

    key = title.key
    profiles = [
        {"id": p["id"], "name": p["name"]}
        for p in config_store.list_profiles(conn)
        if p["kind"] == key.kind
    ]
    state = engine.states([key]).get(key)
    out: dict[str, Any] = {
        "title": title.name,
        "kind": key.kind,
        "profile_id": title.overrides.quality_profile_id,
        "profiles": profiles,
        "files": [
            {
                "name": posixpath.basename(f.path),
                "quality": f.quality,
                "size": format_bytes(f.size_bytes),
            }
            for f in engine.files_of(key)
        ],
        "blocked": [
            {
                "id": b.id,
                "release": b.release_name,
                "indexer": b.indexer,
                "reason": b.reason,
                "at": b.blocked_at.isoformat(),
            }
            for b in engine.blocklist(key)
        ],
    }
    if key.kind == "movie":
        # A film's own wanted flag is not shown: with its file it only says whether it is
        # upgraded. Evicted, it waits for a person to want it again.
        out["evicted"] = bool(state and state.evicted)
        return out
    episodes = engine.episodes(key)
    out["seasons"] = [
        {
            "number": s.number,
            "wanted": s.wanted,
            "evicted": s.evicted,
            "episodes": [
                {
                    "number": e.episode.number,
                    "title": e.title,
                    "air_date": e.air_date.isoformat() if e.air_date else None,
                    "wanted": e.wanted,
                    "has_file": e.has_file,
                    "quality": e.quality,
                }
                for e in episodes
                if e.episode.season == s.number
            ],
        }
        for s in (state.seasons if state else ())
    ]
    return out


def _open(ref: str) -> tuple[sqlite3.Connection, Engine, Title] | Response:
    """The connection, engine and title a route acts on, or the refusal to answer with."""
    engine = _engine()
    if isinstance(engine, Response):
        return engine
    conn = get_db()
    title = _title(conn, engine, ref)
    if title is None:
        return not_found()
    return conn, engine, title


def _answer(conn: sqlite3.Connection, engine: Engine, title: Title) -> Response:
    try:
        return respond_ok(_state(conn, engine, title))
    except UnknownTitle:
        return not_found()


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


@router.get("/api/watch/manage/{ref}")
def manage_state(ref: str, admin: str = Depends(get_current_admin)) -> Response:
    """The title's quality profile and the profiles it may take, its seasons and episodes
    with what is wanted, its files and its blocked releases."""
    opened = _open(ref)
    if isinstance(opened, Response):
        return opened
    return _answer(*opened)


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
            return respond_err("unknown_profile", message="That quality profile is not there.")
    try:
        engine.set_overrides(
            title.key, replace(title.overrides, quality_profile_id=body.profile_id)
        )
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    fresh = engine.title_for(title.key.kind, tmdb_id=title.key.tmdb_id)
    return not_found() if fresh is None else _answer(conn, engine, fresh)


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
        found = engine.states([title.key]).get(title.key)
        # Specials are no part of a show asked for whole.
        every = frozenset(s.number for s in found.seasons if s.number) if found else frozenset()
        requested.disclaim(conn, title.key.kind, title.key.tmdb_id, named, of=every)
    return _answer(conn, engine, title)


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
    return _answer(conn, engine, title)


@router.post("/api/watch/manage/{ref}/search")
def manage_search(ref: str, admin: str = Depends(get_current_admin)) -> Response:
    """Search at once for what the title is missing; ``searching`` is false when nothing is."""
    opened = _write(admin, ref)
    if isinstance(opened, Response):
        return opened
    _conn, engine, title = opened
    try:
        searching = engine.search_now(title.key)
    except UnknownTitle:
        return not_found()
    except EngineUnavailable as exc:
        return respond_err("engine_unavailable", status=503, message=str(exc))
    return respond_ok({"searching": searching})


__all__ = ["router"]
