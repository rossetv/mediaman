"""A download of a title that failed, which is what counts towards giving it up."""

from __future__ import annotations

import sqlite3
import uuid

from mediaman.domain.engine import state


def fail_a_download(
    conn: sqlite3.Connection, kind: str, title_id: int, now: str, *, season: int = -1
) -> list[int]:
    """Send and fail one; returns the seasons (-1 for a film) given up by it."""
    episodes = conn.execute(
        "SELECT id FROM engine_episodes WHERE series_id = ? AND season_number = ?",
        (title_id, season),
    ).fetchall()
    assert kind == "movie" or episodes, f"season {season} of {title_id} has no episodes"
    grab = state.begin_grab(
        conn,
        tracking_id=uuid.uuid4().hex,
        kind=kind,
        title_id=title_id,
        release_title="Example.Release",
        origin="press",
        now=now,
        episode_ids=[row[0] for row in episodes],
        movie_id=title_id if kind == "movie" else None,
    )
    failed = state.fail_release(conn, grab, now, error="x")
    assert failed is not None
    return failed
