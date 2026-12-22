"""Admin JSON route of the Engine check: what stands in the engine's way. It only reads, and is
absent (404) while the engine gate is off.

The engine's modules are imported inside the handler, so a started app with the gate off
loads none of them.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.library.scanner.repository import read_delete_allowed_roots_setting
from mediaman.platform.db import get_db
from mediaman.web.responses import respond_ok
from mediaman.web.routes.settings.engine_common import require_engine

router = APIRouter(
    prefix="/api/engine", dependencies=[Depends(require_engine), Depends(get_current_admin)]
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
