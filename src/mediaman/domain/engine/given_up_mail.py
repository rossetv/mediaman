"""The "couldn't find it" mail a crash or a locked database may have lost.

A season or movie gives up in one transaction, and its requesters' requests are closed after
it commits (``failures``). When the process stops between the two, the title has given up and
its request stays open. ``send_owed`` closes those at engine start; closing a request that is
already closed changes nothing, so it can run on every start.
"""

from __future__ import annotations

import sqlite3

from mediaman.domain.engine.failures import _mail_given_up
from mediaman.domain.engine.state import GAVE_UP_SQL


def send_owed(conn: sqlite3.Connection) -> None:
    """Close the requests of every season and movie that has given up, as ``failures`` does
    when it gives up, so those whose close was lost are closed now."""
    rows = conn.execute(
        "SELECT kind, title_id, season_number FROM engine_wanted_attempts a"
        f" WHERE {GAVE_UP_SQL} ORDER BY kind, title_id, season_number"
    ).fetchall()
    titles: dict[tuple[str, int], list[int]] = {}
    for row in rows:
        seasons = titles.setdefault((row["kind"], row["title_id"]), [])
        if row["kind"] == "tv":
            seasons.append(row["season_number"])
    for (kind, title_id), seasons in titles.items():
        _mail_given_up(conn, kind, title_id, seasons)
