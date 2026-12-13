"""Which media_items rows stand for titles mediaman has already evicted."""

from __future__ import annotations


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
        " AND NOT EXISTS (SELECT 1 FROM audit_log later"
        " WHERE later.media_item_id = ev.media_item_id"
        " AND later.action IN ('evicted', 'deleted') AND later.id > ev.id))"
    )


NOT_EVICTED = not_evicted()
