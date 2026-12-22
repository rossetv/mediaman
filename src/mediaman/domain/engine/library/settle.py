"""A show's numbers in doubt, answered many at a time.

An answer keeps an episode's number or gives it another. A show's answers are judged by
where every episode ends up, not one after another, so episodes that each move along by
one can be moved together.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from mediaman.domain.engine.library import store
from mediaman.platform.db import write_transaction

_SETTLED = (
    "UPDATE engine_episodes SET numbering_review = 0, review_set_by_refresh = 0,"
    " review_reason = NULL, numbering_settled = 1 WHERE id = ?"
)


def settle(
    conn: sqlite3.Connection,
    series_id: int,
    answers: Mapping[int, tuple[int, int] | None],
    check: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    """Settle the answered episodes of one show; returns how many, and those left.

    Each answer is the season and episode to move to, or None to keep the number. A move
    onto a number another episode still has leaves the whole show as it was. An unlisted
    episode whose number another has cannot be kept, and is left alone. An episode no
    longer flagged is passed over. With *check* nothing is written.
    """
    with write_transaction(conn):
        conn.execute("SAVEPOINT settle")
        settled, left, refused = _write(conn, series_id, answers)
        if check or refused:
            conn.execute("ROLLBACK TO settle")
        conn.execute("RELEASE settle")
    return 0 if refused else settled, left


def _write(
    conn: sqlite3.Connection, series_id: int, answers: Mapping[int, tuple[int, int] | None]
) -> tuple[int, list[dict[str, Any]], bool]:
    """Write every answer, then judge each against where all of them ended up. The last
    value says a move clashes, so that nothing written here may stand."""
    series = store.get_series(conn, series_id)
    flagged = {
        row["id"]: row
        for row in conn.execute(
            "SELECT * FROM engine_episodes WHERE series_id = ? AND numbering_review = 1",
            (series_id,),
        )
    }
    asked = {ep: place for ep, place in answers.items() if ep in flagged}
    if series is None or not asked:
        return 0, [], False
    moves = {ep: place for ep, place in asked.items() if place is not None}
    for ep, (season, number) in moves.items():
        store.add_season(conn, series_id, season, series["monitor_new"] != "none")
        conn.execute(
            "UPDATE engine_episodes SET season_number = ?, episode_number = ? WHERE id = ?",
            (season, number, ep),
        )
    settled = 0
    refused = False
    left: list[dict[str, Any]] = []
    for ep, place in asked.items():
        if place is None:
            row = flagged[ep]
            place = row["season_number"], row["episode_number"]
            holder = _keep_refused_by(conn, series_id, ep, place)
        else:
            holder = conn.execute(
                "SELECT title FROM engine_episodes WHERE series_id = ? AND season_number = ?"
                " AND episode_number = ? AND id != ?",
                (series_id, *place, ep),
            ).fetchone()
            refused = refused or holder is not None
        if holder is None:
            conn.execute(_SETTLED, (ep,))
            settled += 1
        else:
            left.append(
                {
                    "series_id": series_id,
                    "episode_id": ep,
                    "error": "taken",
                    "number": list(place),
                    "by": holder["title"] or "another episode",
                }
            )
    return settled, left, refused


def _keep_refused_by(
    conn: sqlite3.Connection, series_id: int, episode_id: int, place: tuple[int, int]
) -> sqlite3.Row | None:
    """The episode that stops an unlisted one keeping its number, by the rule a single
    answer is held to; None when it may stay."""
    contested = conn.execute(
        "SELECT 1 FROM engine_episodes k WHERE k.id = ? AND k.gone_from_source_at IS NOT NULL"
        f" AND {store._CONTESTED}",
        (episode_id,),
    ).fetchone()
    if contested is None:
        return None
    holder: sqlite3.Row = conn.execute(
        "SELECT title FROM engine_episodes WHERE series_id = ? AND id != ?"
        " AND ((season_number = ? AND episode_number = ?)"
        " OR (gone_from_source_at IS NULL AND source_season = ? AND source_episode = ?))"
        " ORDER BY gone_from_source_at IS NOT NULL",
        (series_id, episode_id, *place, *place),
    ).fetchone()
    return holder
