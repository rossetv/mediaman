"""Shared redownload helper: audit-ID selection.

Used for films and seasons alike, and dependency-free to avoid an import cycle with
.redownload.
"""

from __future__ import annotations


def _redownload_audit_id(
    *,
    media_type: str,
    tmdb_id: int | None,
    tvdb_id: int | None,
    season_number: int | None = None,
) -> str:
    """Pick a stable audit-log media_item_id for a redownload.

    Prefers tmdb:<id> (names a film or a show), then tvdb:<id>. The
    prefix makes the column self-describing so the storage panel cannot match an opaque integer
    against unrelated UUIDs. A season appends ``:s<season>`` so one season's re-download is not
    taken for another's.
    """
    if tmdb_id is not None:
        return f"tmdb:{tmdb_id}"
    if tvdb_id is not None:
        if season_number is not None:
            return f"tvdb:{tvdb_id}:s{season_number}"
        return f"tvdb:{tvdb_id}"
    # Should never happen — caller guarantees at least one stable id is
    # present before we reach here.
    return f"redownload:{media_type}"
