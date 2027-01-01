"""One claim on a title: whoever downloads, moves, evicts or deletes it asks first.

Nothing is kept for it: what already says a title is being worked on is read. ``kind`` is
``movie`` or ``tv``, and a season of None means the whole title. Whoever starts work asks
inside its own write transaction.
"""

from __future__ import annotations

import sqlite3

from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso

#: What a person is told who would delete or swap a title that is being moved.
BEING_MOVED = "It’s being moved to another disk. Try again in a few minutes."
_MOVED = "being moved to another disk"
#: The states of a move that is being carried out; a queued one holds nothing yet.
_MOVING = ("copying", "copied", "switched")
_TABLE = {"movie": "engine_movies", "tv": "engine_series"}
# The films' or episodes' ids a title or season is made of.
_SLOTS = {
    "movie": "SELECT id FROM engine_movies WHERE id = :title",
    "tv": "SELECT id FROM engine_episodes WHERE series_id = :title"
    " AND (:season IS NULL OR season_number = :season)",
}


def held(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season: int | None,
    *,
    grabbing: bool = False,
) -> str | None:
    """Why nothing else is to start on the title now, as words that follow "it is"; None when
    nothing holds it. With *grabbing* its downloads and copy swaps do not count: a download may
    join another, and a swap sends its own."""
    values = {"title": title_id, "season": season}
    marks = ", ".join("?" * len(_MOVING))
    if conn.execute(
        "SELECT 1 FROM engine_moves WHERE kind = ? AND title_id = ?"  # nosec B608
        f" AND (? IS NULL OR season IS NULL OR season = ?) AND state IN ({marks})",
        (kind, title_id, season, season, *_MOVING),
    ).fetchone():
        return _MOVED
    items = _media_items(conn, kind, title_id, season)
    if _any_of(conn, "delete_intents WHERE completed_at IS NULL", "media_item_id", items) or (
        _any_of(conn, "scheduled_actions WHERE delete_status = 'deleting'", "media_item_id", items)
    ):
        return "being deleted"
    if grabbing:
        return None
    column = "movie_id" if kind == "movie" else "episode_id"
    if conn.execute(
        f"SELECT 1 FROM engine_grab_items WHERE active = 1 AND {column} IN ({_SLOTS[kind]})",  # nosec B608
        values,
    ).fetchone():
        return "being downloaded"
    # Imported here: it reaches the engine, which imports this.
    from mediaman.domain.media_actions.swap import UNDER_WAY

    steps = ", ".join(f"'{step}'" for step in UNDER_WAY)
    if _any_of(conn, f"title_swaps WHERE step IN ({steps})", "media_id", items):
        return "getting another copy"
    return None


def being_moved(conn: sqlite3.Connection, kind: str, title_id: int, season: int | None) -> bool:
    """Whether a move of the title is under way; asked inside the caller's write transaction."""
    return held(conn, kind, title_id, season) == _MOVED


def _media_items(
    conn: sqlite3.Connection, kind: str, title_id: int, season: int | None
) -> list[str]:
    """The ids Plex's side knows the title by."""
    films = kind == "movie"
    rows = conn.execute(
        f"SELECT m.id FROM media_items m JOIN {_TABLE[kind]} t ON t.tmdb_id = m.tmdb_id"  # nosec B608
        " WHERE t.id = ? AND (m.media_type = 'movie') = ?"
        " AND (? IS NULL OR m.season_number = ?)",
        (title_id, films, season, season),
    )
    return [row[0] for row in rows]


def _any_of(conn: sqlite3.Connection, where: str, column: str, ids: list[str]) -> bool:
    if not ids:
        return False
    marks = ", ".join("?" * len(ids))
    found = conn.execute(f"SELECT 1 FROM {where} AND {column} IN ({marks})", ids)  # nosec B608
    return found.fetchone() is not None


def two_copies(conn: sqlite3.Connection, kind: str, title_id: int, season: int | None) -> bool:
    """Whether a parted copy of the title is on a disk that is there."""
    found = conn.execute(
        "SELECT 1 FROM engine_parted_files p"  # nosec B608
        " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
        " JOIN engine_root_folders r ON r.id = f.root_folder_id"
        " LEFT JOIN engine_disks d ON d.id = r.disk_id"
        f" WHERE p.kind = :slot_kind AND p.slot_id IN ({_SLOTS[kind]})"
        " AND d.away_since IS NULL AND d.state IS NOT 'gone'",
        {
            "slot_kind": "movie" if kind == "movie" else "episode",
            "title": title_id,
            "season": season,
        },
    )
    return found.fetchone() is not None


def take_move(conn: sqlite3.Connection, move_id: int) -> bool:
    """Mark the queued move as begun, unless its title is held or has two copies."""
    with write_transaction(conn):
        move = conn.execute(
            "SELECT kind, title_id, season FROM engine_moves WHERE id = ? AND state = 'queued'",
            (move_id,),
        ).fetchone()
        if move is None:
            return False
        title = (move["kind"], move["title_id"], move["season"])
        if held(conn, *title) or two_copies(conn, *title):
            return False
        now = now_iso()
        conn.execute(
            "UPDATE engine_moves SET state = 'copying', error = NULL, started_at = ?, updated_at = ?"
            " WHERE id = ?",
            (now, now, move_id),
        )
    return True
