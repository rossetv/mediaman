"""What the engine should download, and the eviction rules that keep it from re-downloading.

Eviction is the owner's own deletion of watched media, so an evicted title or season
stays unmonitored until a person asks for it again (``redownload``). Whether a file is
below the profile's cutoff is the caller's call: ``below_cutoff`` is passed in, and this
module never ranks qualities. Each write commits before it returns, as the state store's do.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from mediaman.domain.engine.library.store import _table, unknown_quality_at_cutoff
from mediaman.domain.engine.state import RESET_ATTEMPTS_SQL, own_transaction

# The file row and the title's profile: its own, else its library's, with the title's
# overrides on top. None when neither the title nor its library names a profile.
BelowCutoff = Callable[[sqlite3.Row, Mapping[str, Any] | None], bool]

_FIXED_PROFILE_FIELDS = frozenset({"id", "name", "kind"})


class _Profiles:
    """Every profile, read once, resolved per title on demand."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT * FROM engine_quality_profiles").fetchall()
        self._rows: dict[int, dict[str, Any]] = {r["id"]: dict(r) for r in rows}
        self._resolved: dict[tuple[int | None, str | None], dict[str, Any] | None] = {}

    def resolve(self, profile_id: int | None, overrides: str | None) -> dict[str, Any] | None:
        key = (profile_id, overrides)
        if key not in self._resolved:
            self._resolved[key] = self._apply(profile_id, overrides)
        return self._resolved[key]

    def _apply(self, profile_id: int | None, overrides: str | None) -> dict[str, Any] | None:
        base = self._rows.get(profile_id) if profile_id is not None else None
        if base is None:
            return None
        changes = json.loads(overrides) if overrides else {}
        if not isinstance(changes, dict):
            raise ValueError(f"profile overrides must be an object: {overrides!r}")
        unknown = set(changes) - (set(base) - _FIXED_PROFILE_FIELDS)
        if unknown:
            raise ValueError(f"unknown profile override fields: {sorted(unknown)}")
        profile = dict(base)
        for name, value in changes.items():
            # Stored as the profile row holds it: 0/1 flags, JSON text for lists.
            if isinstance(value, bool):
                value = int(value)
            elif isinstance(value, list | dict):
                value = json.dumps(value)
            profile[name] = value
        return profile


def _needs_file(
    file_row: sqlite3.Row | None, profile: Mapping[str, Any] | None, below: BelowCutoff
) -> bool:
    if file_row is None:
        return True
    if unknown_quality_at_cutoff(file_row):
        return False
    return below(file_row, profile)


_EPISODES_FROM = (
    " FROM engine_episodes e"
    " JOIN engine_series s ON s.id = e.series_id"
    " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
)
_EPISODES_WHERE = (
    " WHERE s.monitored = 1 AND n.monitored = 1 AND n.evicted_at IS NULL AND e.monitored = 1"
    # A search under a number the source has dropped or disputed would grab the wrong episode,
    # unless a person kept the dropped one (numbering_settled is cleared when one goes).
    " AND e.numbering_review = 0"
    " AND (e.gone_from_source_at IS NULL OR e.numbering_settled = 1)"
)
_MOVIES_FROM = " FROM engine_movies m"
_MOVIES_WHERE = " WHERE m.monitored = 1 AND m.evicted_at IS NULL"


def _wanted(
    conn: sqlite3.Connection,
    titles_sql: str,
    files_sql: str,
    below_cutoff: BelowCutoff,
) -> list[sqlite3.Row]:
    rows = conn.execute(titles_sql).fetchall()
    files = {f["id"]: f for f in conn.execute(files_sql)}
    profiles = _Profiles(conn)
    return [
        row
        for row in rows
        if _needs_file(
            files.get(row["file_id"]),
            profiles.resolve(row["resolved_profile_id"], row["resolved_overrides"]),
            below_cutoff,
        )
    ]


def wanted_episodes(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored episodes of monitored, non-evicted seasons with no file or a file below cutoff.

    Each row is the episode's, plus resolved_profile_id and resolved_overrides.
    """
    return _wanted(
        conn,
        "SELECT e.*, COALESCE(s.profile_id, l.profile_id) AS resolved_profile_id,"
        " s.profile_overrides AS resolved_overrides"
        + _EPISODES_FROM
        + " LEFT JOIN engine_library_settings l ON l.plex_library_id = s.plex_library_id"
        + _EPISODES_WHERE
        + " ORDER BY e.series_id, e.season_number, e.episode_number, e.id",
        "SELECT f.*"
        + _EPISODES_FROM
        + " JOIN engine_episode_files f ON f.id = e.file_id"
        + _EPISODES_WHERE,
        below_cutoff,
    )


def wanted_movies(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored, non-evicted movies with no file or a file below cutoff.

    Each row is the movie's, plus resolved_profile_id and resolved_overrides.
    """
    return _wanted(
        conn,
        "SELECT m.*, COALESCE(m.profile_id, l.profile_id) AS resolved_profile_id,"
        " m.profile_overrides AS resolved_overrides"
        + _MOVIES_FROM
        + " LEFT JOIN engine_library_settings l ON l.plex_library_id = m.plex_library_id"
        + _MOVIES_WHERE
        + " ORDER BY m.id",
        "SELECT f.*"
        + _MOVIES_FROM
        + " JOIN engine_movie_files f ON f.id = m.file_id"
        + _MOVIES_WHERE,
        below_cutoff,
    )


def mark_evicted(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season: int | None,
    now: str,
    *,
    audit_id: int | None = None,
) -> list[int]:
    """Record an eviction: set evicted_at, unmonitor and clear the file link, in one transaction.

    *kind* is ``"series"`` (with the *season* evicted) or ``"movie"``. Safe to call before
    the files are deleted from disk, so a crash between the two cannot trigger a re-download.
    Returns the ids of the active grabs for that season or movie, for the caller to cancel.
    """
    _table(kind)
    if kind == "series" and season is None:
        raise ValueError("evicting a series needs a season")
    with own_transaction(conn):
        if kind == "movie":
            cur = conn.execute(
                "UPDATE engine_movies SET evicted_at = ?, evicted_by_audit_id = ?, monitored = 0,"
                " file_id = NULL WHERE id = ?",
                (now, audit_id, title_id),
            )
            if cur.rowcount == 0:
                raise LookupError(f"no movie {title_id}")
            grabs = conn.execute(
                "SELECT DISTINCT grab_id FROM engine_grab_items"
                " WHERE active = 1 AND movie_id = ? ORDER BY grab_id",
                (title_id,),
            ).fetchall()
            return [r[0] for r in grabs]
        if conn.execute("SELECT 1 FROM engine_series WHERE id = ?", (title_id,)).fetchone() is None:
            raise LookupError(f"no series {title_id}")
        conn.execute(
            "INSERT OR IGNORE INTO engine_seasons (series_id, season_number) VALUES (?, ?)",
            (title_id, season),
        )
        conn.execute(
            "UPDATE engine_seasons SET evicted_at = ?, evicted_by_audit_id = ?, monitored = 0"
            " WHERE series_id = ? AND season_number = ?",
            (now, audit_id, title_id, season),
        )
        conn.execute(
            "UPDATE engine_episodes SET monitored = 0, file_id = NULL"
            " WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        )
        grabs = conn.execute(
            "SELECT DISTINCT i.grab_id FROM engine_grab_items i"
            " JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE i.active = 1 AND e.series_id = ? AND e.season_number = ? ORDER BY i.grab_id",
            (title_id, season),
        ).fetchall()
        return [r[0] for r in grabs]


def file_vanished(conn: sqlite3.Connection, kind: str, file_id: int) -> int:
    """A scan found a file gone: unmonitor the episodes (kind ``"episode"``) or movie whose
    current file it still is. A file already replaced changes nothing. Returns the rows changed.
    """
    if kind == "episode":
        table = "engine_episodes"
    elif kind == "movie":
        table = "engine_movies"
    else:
        raise ValueError(f"unknown item kind: {kind!r}")
    with own_transaction(conn):
        cur = conn.execute(
            f"UPDATE {table} SET monitored = 0, file_id = NULL WHERE file_id = ?", (file_id,)
        )
    return cur.rowcount


def redownload(
    conn: sqlite3.Connection, kind: str, title_id: int, season: int | None = None, *, now: str
) -> None:
    """A person asked again: the only way evicted_at is cleared.

    Monitors what was evicted, and the series it belongs to (eviction is per season, so
    the series' other seasons keep their own state), and forgets past search failures.
    Episodes the source no longer lists stay unmonitored, unless a person kept them.
    """
    _table(kind)
    if kind == "series" and season is None:
        raise ValueError("a series redownload needs a season")
    with own_transaction(conn):
        if kind == "movie":
            cur = conn.execute(
                "UPDATE engine_movies SET evicted_at = NULL, evicted_by_audit_id = NULL,"
                " monitored = 1 WHERE id = ?",
                (title_id,),
            )
            if cur.rowcount == 0:
                raise LookupError(f"no movie {title_id}")
            conn.execute(RESET_ATTEMPTS_SQL, ("movie", title_id, -1, now))
            return
        cur = conn.execute(
            "UPDATE engine_seasons SET evicted_at = NULL, evicted_by_audit_id = NULL, monitored = 1"
            " WHERE series_id = ? AND season_number = ?",
            (title_id, season),
        )
        if cur.rowcount == 0:
            raise LookupError(f"no season {season} of series {title_id}")
        conn.execute("UPDATE engine_series SET monitored = 1 WHERE id = ?", (title_id,))
        conn.execute(
            "UPDATE engine_episodes SET monitored = 1"
            " WHERE series_id = ? AND season_number = ?"
            " AND (gone_from_source_at IS NULL OR numbering_settled = 1)",
            (title_id, season),
        )
        conn.execute(RESET_ATTEMPTS_SQL, ("tv", title_id, season, now))
