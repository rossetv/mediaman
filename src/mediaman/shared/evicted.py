"""Which media_items rows stand for titles mediaman has already evicted."""

from __future__ import annotations

import sqlite3

#: The audit detail of a title that left the library with its disk.
GONE_DETAIL = "disk_gone"
#: The audit detail of a title that went for the room the fast disks keep for new titles.
FOR_NEW_DETAIL = "for_new"


def _came_back(line: str) -> str:
    """SQL true of an audit line (named *line*) of a title that left with its disk and is back:
    the line stays, as the log is append-only, and its ``deleted_media`` row is taken away."""
    return (
        f"({line}.action = 'evicted' AND {line}.detail IS '{GONE_DETAIL}'"  # nosec B608
        f" AND NOT EXISTS (SELECT 1 FROM deleted_media dm WHERE dm.audit_id = {line}.id))"
    )


def not_evicted(table: str = "media_items") -> str:
    """SQL true of a media_items row (named *table* in the query) unless its latest removal
    was an eviction made since it was added: such a row only waits for the next scan to drop
    it, and is not on disk.

    *table* must be a fixed name or alias written in code, never a value from outside.
    """
    if not table.isidentifier():
        raise ValueError(f"not a table name: {table!r}")
    # rationale: *table* is a bare identifier checked above, written in code; no value enters
    return (
        f"NOT EXISTS (SELECT 1 FROM audit_log ev WHERE ev.media_item_id = {table}.id"  # nosec B608
        f" AND ev.action = 'evicted' AND ev.created_at >= COALESCE({table}.added_at, '')"
        f" AND NOT {_came_back('ev')}"
        " AND NOT EXISTS (SELECT 1 FROM audit_log later"
        " WHERE later.media_item_id = ev.media_item_id"
        " AND later.action IN ('evicted', 'deleted') AND later.id > ev.id))"
    )


NOT_EVICTED = not_evicted()


def says_files_there(table: str, removed_at: str) -> str:
    """SQL true of a media_items row (named *table*) whose files mediaman knows are there
    though it was removed at *removed_at* (NULL for not): it was added or scanned since, or is
    kept, as one removed only in part may be. Binds ``:now``.

    Both must be fixed SQL written in code, never a value from outside.
    """
    live = "(k.action = 'protected_forever' OR k.execute_at >= :now)"
    # rationale: fixed SQL written in code; no value enters
    return (
        f"(COALESCE({removed_at}, '') <= COALESCE({table}.added_at, '')"  # nosec B608
        f" OR COALESCE({table}.last_scanned_at, '') > {removed_at}"
        f" OR EXISTS (SELECT 1 FROM audit_log back WHERE back.media_item_id = {table}.id"
        f" AND back.created_at = {removed_at} AND {_came_back('back')})"
        f" OR EXISTS (SELECT 1 FROM scheduled_actions k WHERE k.media_item_id = {table}.id"
        f" AND k.action IN ('protected_forever', 'snoozed') AND {live})"
        " OR EXISTS (SELECT 1 FROM kept_shows k"
        f" WHERE k.show_rating_key = {table}.show_rating_key AND {live}))"
    )


def has_titles(conn: sqlite3.Connection, *folders: str) -> bool:
    """Whether mediaman records a title still there, not evicted, stored in any of *folders*."""
    for folder in set(folders):
        base = folder.rstrip("/")
        found = conn.execute(
            "SELECT 1 FROM media_items WHERE (file_path = ? OR substr(file_path, 1, ?) = ?) "
            f"AND {not_evicted()} LIMIT 1",
            (folder, len(base) + 1, base + "/"),
        ).fetchone()
        if found:
            return True
    return False


def still_evicted(
    conn: sqlite3.Connection, *, movie: bool, tmdb_id: int, season_number: int | None = None
) -> bool:
    """Whether the title *tmdb_id* (the one season *season_number*, where given) was evicted by
    mediaman and nothing removed it after: an admin's deletion since makes it no longer one.

    A removal of the same Plex item, or of the same show by its TVDB id, counts as one of it.
    """
    kind = "d.media_type = 'movie'" if movie else "d.media_type != 'movie'"
    season = "(:season IS NULL OR d.season_number IS NULL OR d.season_number = :season)"
    # rationale: kind and season are fixed SQL written above; values enter as parameters
    row = conn.execute(
        "WITH ev AS (SELECT a.id, a.media_item_id, d.tvdb_id FROM audit_log a"  # nosec B608
        " JOIN deleted_media d ON d.audit_id = a.id WHERE a.action = 'evicted'"
        f" AND d.tmdb_id = :tmdb AND {kind} AND {season})"
        " SELECT a.action FROM audit_log a LEFT JOIN deleted_media d ON d.audit_id = a.id"
        " WHERE a.action IN ('evicted', 'deleted')"
        " AND (a.id IN (SELECT id FROM ev) OR a.media_item_id IN (SELECT media_item_id FROM ev)"
        f" OR (d.tmdb_id = :tmdb AND {kind})"
        f" OR ({kind} AND d.tvdb_id IN (SELECT tvdb_id FROM ev)))"
        f" AND {season} ORDER BY a.id DESC LIMIT 1",
        {"tmdb": tmdb_id, "season": season_number},
    ).fetchone()
    return row is not None and row[0] == "evicted"
