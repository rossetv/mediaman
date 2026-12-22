"""SQL operations on the ``media_items`` table.

**What.** The table-group-1 repository helpers: the per-scan ``upsert_media_item``
write, the monotonic ``update_last_watched`` watch-clock advance, the orphan
guard's ``count_items_in_libraries`` / ``fetch_ids_in_libraries`` reads, and the
``delete_media_items`` bulk remove.

**Why.** Centralising every ``media_items`` statement here keeps the engine and
scan loop reading as orchestration rather than a pile of SQL literals,
and makes the schema contract — column set, ON CONFLICT mutability, the
``MAX(...)`` no-rewind guard — visible in one place.

**Forbids.** Pure SQL only: no crypto, no token logic, and no transaction
management for the delete helpers — ``delete_media_items`` deliberately opens
no transaction so the caller can keep it atomic with the sibling
``scheduled_actions`` delete.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime

from mediaman.domain.library.scanner.repository.rekeyed import episode_keys_json
from mediaman.shared.format import ensure_tz as _ensure_tz
from mediaman.shared.time import now_iso
from mediaman.shared.time import parse_iso_utc as _parse_iso_utc

logger = logging.getLogger(__name__)


def upsert_media_item(
    conn: sqlite3.Connection,
    *,
    item: Mapping[str, object],
    library_id: str,
    media_type: str,
    arr_date: str | None,
    radarr_id: int | None = None,
    sonarr_id: int | None = None,
    set_radarr_id: bool = False,
    set_sonarr_id: bool = False,
    keep_added_at: bool = False,
) -> None:
    """Insert or update a media item record.

    Uses *arr_date* (the engine's import date) when available, else falls back
    to Plex's ``addedAt``. The ``added_at`` column is updated to reflect the
    best known date, except with *keep_added_at*, when a stored one stays.

    Mutable vs immutable columns (ON CONFLICT contract): ``id`` (which
    equals ``plex_rating_key``) is the only immutable identity column —
    it is the conflict target and is never rewritten. **Every** other
    column is mutable metadata that the latest Plex view owns, so
    each is refreshed on conflict. This deliberately includes
    ``plex_library_id``, ``show_title`` and ``season_number``: a Plex
    section re-org moves an item between libraries, and leaving a stale
    ``plex_library_id`` would mis-attribute the row in the orphan guard's
    universe (``count_items_in_libraries`` / ``fetch_ids_in_libraries``),
    under-counting the new library and leaving a ghost in the old one.

    The exceptions are ``radarr_id`` / ``sonarr_id``: on conflict each is
    rewritten only when *set_radarr_id* / *set_sonarr_id* is true.
    ``tracked_files`` is stored as a JSON array of ``{"path", "size"}``,
    or NULL when Plex reported no files. ``episode_count`` is NULL for a
    movie and where Plex names no episode. ``last_tmdb_id`` and
    ``last_tvdb_id`` outlive an id Plex no longer has. ``first_listed_at`` stays as first stored.
    An ``unlisted`` of 2, listed with none of its files there, stays until the
    disk is next looked at: the run that lists it does that only later.
    """
    now = now_iso()
    tracked = item.get("tracked_files")
    tracked_json = json.dumps(tracked) if isinstance(tracked, list) and tracked else None

    added_at: str
    if arr_date:
        parsed = _parse_iso_utc(arr_date)
        added_at = parsed.astimezone(UTC).isoformat() if parsed else arr_date
    else:
        raw = item.get("added_at")
        if isinstance(raw, datetime):
            added_at = _ensure_tz(raw).astimezone(UTC).isoformat()
        elif isinstance(raw, str):
            parsed = _parse_iso_utc(raw)
            added_at = parsed.astimezone(UTC).isoformat() if parsed else raw
        elif raw is None:
            added_at = now
        else:
            added_at = str(raw)

    conn.execute(
        """
        INSERT INTO media_items (
            id, title, media_type, show_title, season_number,
            plex_library_id, plex_rating_key, show_rating_key,
            added_at, file_path, file_size_bytes, poster_path, last_scanned_at,
            tmdb_id, tvdb_id, tracked_files, radarr_id, sonarr_id,
            episode_count, episode_keys, year, last_tmdb_id, last_tvdb_id,
            first_listed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            media_type = excluded.media_type,
            show_title = excluded.show_title,
            season_number = excluded.season_number,
            plex_library_id = excluded.plex_library_id,
            show_rating_key = excluded.show_rating_key,
            added_at = CASE WHEN ? THEN media_items.added_at ELSE excluded.added_at END,
            file_path = excluded.file_path,
            file_size_bytes = excluded.file_size_bytes,
            poster_path = excluded.poster_path,
            last_scanned_at = excluded.last_scanned_at,
            tmdb_id = excluded.tmdb_id,
            tvdb_id = excluded.tvdb_id,
            tracked_files = excluded.tracked_files,
            episode_count = excluded.episode_count,
            episode_keys = excluded.episode_keys,
            year = excluded.year,
            unlisted = CASE WHEN media_items.unlisted = 2 THEN 2 ELSE 0 END,
            last_tmdb_id = COALESCE(
                excluded.tmdb_id, media_items.tmdb_id, media_items.last_tmdb_id
            ),
            last_tvdb_id = COALESCE(
                excluded.tvdb_id, media_items.tvdb_id, media_items.last_tvdb_id
            ),
            radarr_id = CASE WHEN ? THEN excluded.radarr_id ELSE media_items.radarr_id END,
            sonarr_id = CASE WHEN ? THEN excluded.sonarr_id ELSE media_items.sonarr_id END
        """,
        (
            item["plex_rating_key"],
            item["title"],
            media_type,
            item.get("show_title"),
            item.get("season_number"),
            int(library_id) if str(library_id).isdigit() else library_id,
            item["plex_rating_key"],
            item.get("show_rating_key"),
            added_at,
            item.get("file_path", ""),
            item.get("file_size_bytes", 0),
            item.get("poster_path"),
            now,
            item.get("tmdb_id"),
            item.get("tvdb_id"),
            tracked_json,
            radarr_id,
            sonarr_id,
            item.get("episode_count") or None,
            episode_keys_json(item),
            item.get("year"),
            item.get("tmdb_id"),
            item.get("tvdb_id"),
            now,
            keep_added_at,
            set_radarr_id,
            set_sonarr_id,
        ),
    )


def update_last_watched(
    conn: sqlite3.Connection,
    media_id: str,
    watch_history: Sequence[Mapping[str, object]],
) -> None:
    """Store the most recent watch timestamp for a media item.

    Monotonic: the stored ``last_watched_at`` is only advanced, never
    rewound. Plex's paginated watch history may return an older slice on
    a re-scan; advancing only is the correct monotonic contract — dragging
    the timestamp backwards would re-qualify the item for deletion. We
    compare in SQL via ``MAX(...)`` so the guard is atomic with the write.
    """
    if not watch_history:
        return
    viewed_ats = [h["viewed_at"] for h in watch_history if isinstance(h.get("viewed_at"), datetime)]
    if not viewed_ats:
        return
    # mypy can't see through the isinstance filter above into the comprehension,
    # so narrow once more here. Each entry is guaranteed datetime by the guard.
    latest_dt = max(v for v in viewed_ats if isinstance(v, datetime))
    latest_iso = _ensure_tz(latest_dt).astimezone(UTC).isoformat()
    # Use MAX(...) so we never rewind: if the existing value is later
    # (or equal) the column is left unchanged; NULL is treated as
    # ``-infinity`` via COALESCE so a first write always sticks.
    conn.execute(
        "UPDATE media_items "
        "SET last_watched_at = MAX(?, COALESCE(last_watched_at, '')) "
        "WHERE id = ?",
        (latest_iso, media_id),
    )


def count_items_in_libraries(conn: sqlite3.Connection, library_ids: list[int]) -> int:
    """Return the total number of ``media_items`` in *library_ids*."""
    if not library_ids:
        return 0
    lp = ",".join("?" * len(library_ids))
    # rationale: IN-clause batching — only "?" placeholders interpolated; every value is bound
    row = conn.execute(  # nosec B608
        f"SELECT COUNT(*) AS n FROM media_items WHERE plex_library_id IN ({lp})",
        tuple(library_ids),
    ).fetchone()
    return row["n"] if row else 0


def fetch_ids_in_libraries(conn: sqlite3.Connection, library_ids: list[int]) -> list[str]:
    """Return every ``media_items.id`` belonging to *library_ids*.

    Chunks into groups of 500 to stay below SQLite's parameter limit.
    """
    ids: list[str] = []
    for start in range(0, len(library_ids), 500):
        chunk = library_ids[start : start + 500]
        lp = ",".join("?" * len(chunk))
        # rationale: IN-clause batching — only "?" placeholders interpolated; every value is bound
        rows = conn.execute(  # nosec B608
            f"SELECT id FROM media_items WHERE plex_library_id IN ({lp})",
            tuple(chunk),
        ).fetchall()
        ids.extend(r["id"] for r in rows)
    return ids


def fetch_places(conn: sqlite3.Connection, media_ids: Iterable[str]) -> set[tuple[str, int | None]]:
    """Return the stored path and season of each of *media_ids* in the library."""
    places = set()
    for media_id in media_ids:
        row = conn.execute(
            "SELECT file_path, season_number FROM media_items WHERE id = ?", (media_id,)
        ).fetchone()
        if row is not None:
            places.add((row["file_path"], row["season_number"]))
    return places


#: ``eviction_meta`` key of the places whose Plex watch history the last scan or sync could not read.
HISTORY_UNREAD_KEY = "history_unread"


def write_history_unread(conn: sqlite3.Connection, places: Iterable[tuple[object, object]]) -> None:
    """Record *places* (path and season) as those whose last watch is not known. No commit."""
    conn.execute(
        "INSERT INTO eviction_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (HISTORY_UNREAD_KEY, json.dumps(sorted(places, key=repr))),
    )


def read_history_unread(conn: sqlite3.Connection) -> set[tuple[object, object]]:
    """Return write_history_unread's record; a malformed one is read as no place."""
    row = conn.execute(
        "SELECT value FROM eviction_meta WHERE key = ?", (HISTORY_UNREAD_KEY,)
    ).fetchone()
    try:
        stored = json.loads(row[0]) if row else []
    except (TypeError, ValueError):
        return set()
    if not isinstance(stored, list):
        return set()
    return {(p[0], p[1]) for p in stored if isinstance(p, list) and len(p) == 2}


def fetch_ids_touched_since(conn: sqlite3.Connection, since: str) -> set[str]:
    """Return the items another run saw in Plex, or anyone scheduled or kept, at *since* or later."""
    rows = conn.execute(
        "SELECT id FROM media_items WHERE last_scanned_at >= ? "
        "UNION SELECT media_item_id FROM scheduled_actions "
        "WHERE scheduled_at >= ? OR snoozed_at >= ?",
        (since, since, since),
    )
    return {row["id"] for row in rows}


def delete_media_items(conn: sqlite3.Connection, ids: list[str]) -> None:
    """Delete ``media_items`` rows, and the Watch progress saved against them, in chunks.

    Besides the ``media_items`` DELETE this removes the ``watch_progress``
    rows that point at them; rekeyed.save_pruned_progress comes first, to
    save what is to outlive them. The matching
    ``scheduled_actions`` rows belong to the ``scheduled_actions``
    repository and are removed by
    scheduled_actions.delete_actions_for_media_items, which the
    scanner's delete phase calls first while holding one transaction
    around both so the pair stays atomic (a crash between them must not
    orphan a ``scheduled_actions`` row against a deleted ``media_items``
    row). This function therefore opens no transaction of its own.
    """
    if not ids:
        return
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        placeholders = ",".join("?" * len(chunk))
        # rationale: IN-clause batching — only "?" placeholders interpolated; every value is bound
        conn.execute(  # nosec B608
            f"DELETE FROM watch_progress WHERE media_item_id IN ({placeholders})",
            tuple(chunk),
        )
        conn.execute(  # nosec B608
            f"DELETE FROM media_items WHERE id IN ({placeholders})",
            tuple(chunk),
        )
