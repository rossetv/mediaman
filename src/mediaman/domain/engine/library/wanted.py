"""What the engine should download, and the eviction rules that keep it from re-downloading.

Eviction is the owner's own deletion of watched media, so an evicted title or season
stays unmonitored until a person asks for it again (``redownload``). Whether a file is
below the profile's cutoff is the caller's call: ``below_cutoff`` is passed in, and this
module never ranks qualities.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from mediaman.domain.engine.library.store import _table, unknown_quality_at_cutoff
from mediaman.platform.db import write_transaction

BelowCutoff = Callable[[sqlite3.Row, sqlite3.Row | None], bool]


def _profile(conn: sqlite3.Connection, profile_id: int | None) -> sqlite3.Row | None:
    if profile_id is None:
        return None
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM engine_quality_profiles WHERE id = ?", (profile_id,)
    ).fetchone()
    return row


def _needs_file(
    file_row: sqlite3.Row | None, profile: sqlite3.Row | None, below: BelowCutoff
) -> bool:
    if file_row is None:
        return True
    if unknown_quality_at_cutoff(file_row):
        return False
    return below(file_row, profile)


def wanted_episodes(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored episodes of monitored, non-evicted seasons with no file or a file below cutoff."""
    rows = conn.execute(
        "SELECT e.*, s.profile_id AS profile_id, f.id AS f_id FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " LEFT JOIN engine_episode_files f ON f.id = e.file_id"
        " WHERE s.monitored = 1 AND n.monitored = 1 AND n.evicted_at IS NULL AND e.monitored = 1"
        " ORDER BY e.series_id, e.season_number, e.episode_number, e.id"
    ).fetchall()
    out = []
    for row in rows:
        file_row = (
            conn.execute(
                "SELECT * FROM engine_episode_files WHERE id = ?", (row["f_id"],)
            ).fetchone()
            if row["f_id"] is not None
            else None
        )
        if _needs_file(file_row, _profile(conn, row["profile_id"]), below_cutoff):
            out.append(row)
    return out


def wanted_movies(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored, non-evicted movies with no file or a file below cutoff."""
    rows = conn.execute(
        "SELECT * FROM engine_movies WHERE monitored = 1 AND evicted_at IS NULL ORDER BY id"
    ).fetchall()
    out = []
    for row in rows:
        file_row = (
            conn.execute(
                "SELECT * FROM engine_movie_files WHERE id = ?", (row["file_id"],)
            ).fetchone()
            if row["file_id"] is not None
            else None
        )
        if _needs_file(file_row, _profile(conn, row["profile_id"]), below_cutoff):
            out.append(row)
    return out


def mark_evicted(
    conn: sqlite3.Connection, kind: str, title_id: int, season: int | None, now: str
) -> None:
    """Record an eviction: set evicted_at, unmonitor and clear the file link, in one transaction.

    *kind* is ``"series"`` (with the *season* evicted) or ``"movie"``. Safe to call before
    the files are deleted from disk, so a crash between the two cannot trigger a re-download.
    """
    _table(kind)
    with write_transaction(conn):
        if kind == "movie":
            conn.execute(
                "UPDATE engine_movies SET evicted_at = ?, monitored = 0, file_id = NULL WHERE id = ?",
                (now, title_id),
            )
            return
        if season is None:
            raise ValueError("evicting a series needs a season")
        conn.execute(
            "INSERT OR IGNORE INTO engine_seasons (series_id, season_number) VALUES (?, ?)",
            (title_id, season),
        )
        conn.execute(
            "UPDATE engine_seasons SET evicted_at = ?, monitored = 0"
            " WHERE series_id = ? AND season_number = ?",
            (now, title_id, season),
        )
        conn.execute(
            "UPDATE engine_episodes SET monitored = 0, file_id = NULL"
            " WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        )


def file_vanished(conn: sqlite3.Connection, kind: str, item_id: int) -> None:
    """A scan found the file gone: unmonitor the episode (kind ``"episode"``) or movie."""
    if kind == "episode":
        table = "engine_episodes"
    elif kind == "movie":
        table = "engine_movies"
    else:
        raise ValueError(f"unknown item kind: {kind!r}")
    with write_transaction(conn):
        conn.execute(f"UPDATE {table} SET monitored = 0, file_id = NULL WHERE id = ?", (item_id,))


def redownload(
    conn: sqlite3.Connection, kind: str, title_id: int, season: int | None = None
) -> None:
    """A person asked again: the only way evicted_at is cleared. Monitors what was evicted."""
    _table(kind)
    with write_transaction(conn):
        if kind == "movie":
            conn.execute(
                "UPDATE engine_movies SET evicted_at = NULL, monitored = 1 WHERE id = ?",
                (title_id,),
            )
            return
        if season is None:
            raise ValueError("a series redownload needs a season")
        conn.execute(
            "UPDATE engine_seasons SET evicted_at = NULL, monitored = 1"
            " WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        )
        conn.execute(
            "UPDATE engine_episodes SET monitored = 1 WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        )
