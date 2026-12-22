"""Admin JSON routes of the Engine check: the engine's shadow picks beside what the arrs
grabbed, and what stands in the engine's way. Both only read; both are absent (404) while the
engine gate is off.

The engine's modules are imported inside the handlers, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta
from functools import partial
from typing import Annotated, Any, Literal

import requests
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from mediaman.domain.acquisition.base import ArrError
from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
)

ArrState = Literal["ok", "not_set_up", "unreachable", "not_used"]
_ARRS: tuple[tuple[str, Literal["movie", "tv"]], ...] = (("sonarr", "tv"), ("radarr", "movie"))


@router.get("/shadow")
def shadow_check(
    request: Request,
    days: Annotated[int, Query(ge=1, le=30)] = 7,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    per_page: Annotated[int, Query(ge=1, le=200)] = 50,
    verdict: Literal["differ", "engine_only", "arr_only", "agree"] | None = None,
) -> JSONResponse:
    """The engine's shadow picks of the last *days* beside the arrs' grabs.

    ``{"ok": true, "days", "since", "arrs": {"sonarr": state, "radarr": state},
    "read_since": {"sonarr": iso, "radarr": iso},
    "counts": {"differ", "engine_only", "arr_only", "agree"}, "total", "page", "per_page",
    "rows": [{"verdict", "kind", "title", "year", "season", "engine": [pick], "arr": [pick]}]}``

    A pick is ``{"release_title", "quality", "release_group", "indexer", "size_bytes",
    "episodes": [[season, episode]], "at", "reason"}`` (``reason`` on the engine's side only).
    A state is ``ok``, ``not_set_up``, ``unreachable`` or ``not_used`` (the engine is on, so
    the arrs are not asked); the movies (Radarr) or shows (Sonarr)
    of an arr not ``ok`` are left out, as nothing they did could be set beside the engine's.
    ``read_since`` gives, for each arr read, the time from which its history was read whole
    (later than ``since`` when the window held too many grabs); engine picks before it are left
    out too.
    ``counts`` cover the whole window, ``total`` the rows of *verdict* (all when not given).
    """
    from mediaman.domain.engine import read_cache, shadow

    conn = get_db()
    secret_key = request.app.state.config.secret_key
    since = now_utc() - timedelta(days=days)
    arrs: dict[str, ArrState] = {}
    read_since: dict[str, str] = {}
    theirs: list[Any] = []
    mine: list[Any] = []
    decided = shadow.engine_picks(conn, since)
    # An arr grab is judged against the engine's picks from their first decision, so the
    # history is read back that far, not only to the start of the window.
    read_from = min([since, *(datetime.fromisoformat(p.at) for p in decided)])
    for name, kind in _ARRS:
        if engine_mode() == "on":
            arrs[name] = "not_used"
            continue
        build = build_sonarr_from_db if kind == "tv" else build_radarr_from_db
        try:
            client = build(conn, secret_key)
            if client is None:
                arrs[name] = "not_set_up"
                continue
            picks, complete = read_cache.remembered(
                ("arr_picks", name, days, read_from.isoformat() if read_from < since else None),
                partial(shadow.arr_picks, client, kind, read_from),
            )
        except (ArrError, SafeHTTPError, requests.RequestException, ValueError, ConfigDecryptError):
            logger.warning("the engine check could not read the %s history", name, exc_info=True)
            arrs[name] = "unreachable"
            continue
        arrs[name] = "ok"
        read_since[name] = complete.isoformat()
        theirs += picks
        mine += [p for p in decided if p.kind == kind and datetime.fromisoformat(p.at) >= complete]
    rows = shadow.compare(mine, theirs, since)
    shown = [r for r in rows if verdict is None or r.verdict == verdict]
    start = (page - 1) * per_page
    return respond_ok(
        {
            "days": days,
            "since": since.isoformat(),
            "arrs": arrs,
            "read_since": read_since,
            "counts": shadow.counts(rows),
            "total": len(shown),
            "page": page,
            "per_page": per_page,
            "rows": [r.as_dict() for r in shown[start : start + per_page]],
        }
    )


@router.get("/health")
def engine_health(request: Request) -> JSONResponse:
    """``{"ok": true, "problems": ["...", ...], "held": [{"title", "episodes", "reason"}]}``,
    each problem in plain words; both empty when all is well. Held downloads are in ``held``,
    one entry a title and reason (``episodes`` names each, as S01E02; empty for a film), and not
    again in ``problems``.
    The running engine's own word when there is one, which adds what only it sees (a paused
    or silent download client, a failing indexer); otherwise what its settings show."""
    from mediaman.domain.engine.failures import held_problems
    from mediaman.domain.engine.health_check import engine_problems

    conn = get_db()
    engine = getattr(request.app.state, "engine", None)
    problems = (
        engine.health().problems
        if engine is not None
        else engine_problems(
            conn,
            request.app.state.config.secret_key,
            read_delete_allowed_roots_setting(conn, quiet=True),
        )
    )
    by_release = set(held_problems(conn))
    return respond_ok(
        {"problems": [p for p in problems if p not in by_release], "held": _held(conn)}
    )


def _held(conn: sqlite3.Connection) -> list[dict[str, object]]:
    """The downloads held for a fault of ours, by title and reason, the longest held first."""
    from mediaman.domain.engine.reasons import plain_reason

    rows = conn.execute(
        "SELECT g.kind, g.title_id, COALESCE(s.title, m.title) AS title, g.last_error,"
        " e.season_number, e.episode_number FROM engine_grabs g"
        " LEFT JOIN engine_series s ON g.kind = 'tv' AND s.id = g.title_id"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.state = 'held' AND g.our_fault = 1 ORDER BY g.state_since, g.id"
    ).fetchall()
    held: dict[tuple[str, int, str], tuple[str, set[tuple[int, int]]]] = {}
    for row in rows:
        # Grouped by the words read, so two faults that read alike are said once.
        reason = plain_reason(row["last_error"] or "") or "no reason given"
        _, episodes = held.setdefault(
            (row["kind"], row["title_id"], reason), (row["title"] or "A title", set())
        )
        if row["season_number"] is not None:
            episodes.add((row["season_number"], row["episode_number"]))
    return [
        {
            "title": title,
            "episodes": [f"S{season:02d}E{number:02d}" for season, number in sorted(episodes)],
            "reason": reason,
        }
        for (_, _, reason), (title, episodes) in held.items()
    ]
