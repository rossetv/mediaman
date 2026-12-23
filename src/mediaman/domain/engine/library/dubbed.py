"""The files of a show whose release was tagged in languages that are neither the show's own nor
the wanted one: a person says whether each stays or goes for a right copy (``namesakes.settle``).

They are known by what the store holds alone, so no disk is read. A mark is as it is for a file that
may be another show's (``namesakes.DUBBED``), so no file is asked about twice."""

from __future__ import annotations

import json
import logging
import sqlite3

from mediaman.domain.engine.decide.profiles import base_and_merged
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.library.namesakes import DUBBED
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.state import own_transaction

logger = logging.getLogger(__name__)

# What nobody has judged or picked, and no tag of it as stored rules out, with what is marked.
_ROWS_SQL = (
    "SELECT f.id, f.series_id, f.languages, f.release_title, f.other_show_state AS state"
    " FROM engine_episode_files f JOIN engine_series s ON s.id = f.series_id"
    " LEFT JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
    " WHERE f.other_show_state = 'dubbed' OR (f.other_show_state IS NULL"
    " AND f.other_show_why IS NULL AND COALESCE(g.picked, 0) = 0"
    " AND f.languages != '[]' AND f.languages NOT LIKE '%\"unknown\"%'"
    " AND INSTR(f.languages, '\"' || s.original_language || '\"') = 0)"
    " ORDER BY f.series_id"
)


def look_over(conn: sqlite3.Connection) -> int:
    """Mark the files to ask about, and take the mark off those that are none any more, as when
    another language is wanted since; returns how many are new."""
    found: dict[int, list[sqlite3.Row]] = {}
    for row in conn.execute(_ROWS_SQL).fetchall():
        found.setdefault(row["series_id"], []).append(row)
    on: list[tuple[int]] = []
    off: list[tuple[int]] = []
    for series_id, rows in found.items():
        dubbed = _dubbed(conn, series_id, rows)
        on += [(r["id"],) for r in rows if r["state"] is None and r["id"] in dubbed]
        off += [(r["id"],) for r in rows if r["state"] == DUBBED and r["id"] not in dubbed]
    if on or off:
        with own_transaction(conn):
            conn.executemany(
                f"UPDATE engine_episode_files SET other_show_state = '{DUBBED}' WHERE id = ?"
                " AND other_show_state IS NULL AND other_show_why IS NULL",
                on,
            )
            conn.executemany(
                "UPDATE engine_episode_files SET other_show_state = NULL WHERE id = ?"
                f" AND other_show_state = '{DUBBED}'",
                off,
            )
    return len(on)


def _dubbed(conn: sqlite3.Connection, series_id: int, rows: list[sqlite3.Row]) -> set[int]:
    """Those of *rows*, files of the show, by id."""
    series, wanted = store.get_series(conn, series_id), _wanted(conn, series_id)
    if series is None or wanted is None:
        return set()
    own = series["original_language"]
    found = {
        row["id"]
        for row in rows
        if row["release_title"]
        and wanted.is_foreign(json.loads(row["languages"]), own)
        # By the very name as well: what another program stored may be only its guess.
        and wanted.is_foreign(parse_release(row["release_title"], "tv").languages, own)
    }
    show = namesakes.load_show(conn, series_id) if found else None
    if show is None:
        return set()
    marks = ", ".join("?" for _ in found)
    places: dict[int, list[tuple[int, int]]] = {}
    for file_id, season, number in conn.execute(
        "SELECT file_id, season_number, episode_number FROM engine_episodes"
        f" WHERE file_id IN ({marks})",
        tuple(found),
    ):
        places.setdefault(file_id, []).append((season, number))
    # The word may be of the episode's title.
    return {file_id for file_id, at in places.items() if not show.names_a_language(at)}


def _wanted(conn: sqlite3.Connection, series_id: int) -> QualityProfile | None:
    """The rules of the show, which say the language that is wanted; None for none."""
    # Imported here: what it reads leads back to this package.
    from mediaman.domain.engine.search.context import _profile_rows

    series = store.get_series(conn, series_id)
    if series is None:
        return None
    try:
        found = base_and_merged(*_profile_rows(conn, series), series["profile_overrides"])
    except ValueError:
        logger.warning(
            "the rules of show %s cannot be read, so its files are not judged", series_id
        )
        return None
    return None if found is None else found[1]


def languages_of(conn: sqlite3.Connection, series_id: int) -> tuple[str | None, str | None]:
    """The show's own language and the one wanted for it."""
    series, wanted = store.get_series(conn, series_id), _wanted(conn, series_id)
    return (
        None if series is None else series["original_language"],
        None if wanted is None else wanted.preferred_language,
    )
