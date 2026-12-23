"""Repository functions for the storage panel's reads.

Provides the SQL surface for the dashboard routes: what eviction has done and what it says now
(``audit_log``, ``deleted_media``, ``eviction_notices``, ``eviction_meta``), and the facts of the
titles in each disk's line (``media_items``, ``watch_progress``, ``copy_checks``). The route layer
in `mediaman.web.routes.dashboard` keeps the view-model shaping and depends on these
dataclasses rather than on raw rows.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

from mediaman.domain.eviction.line import ARRIVED_TODAY_FOR
from mediaman.shared.evicted import not_evicted
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.repository.watch_progress import set_aside_film_watches

# The redownload index only needs the most-recent timestamp per title to
# decide whether an evicted title was fetched again. A re-download that
# predates the eviction by a year is irrelevant, so bound the scan to the
# last 12 months rather than loading the entire audit_log on every render.
_REDOWNLOAD_WINDOW_DAYS = 365
# SQLite refuses more bound values than this in older builds.
_CHUNK = 500


@dataclass(frozen=True)
class RedownloadAuditRow:
    media_item_id: str
    created_at: str


@dataclass(frozen=True)
class EvictedRow:
    """One ``evicted`` audit row with the identity of what was removed."""

    audit_id: int
    media_item_id: str
    created_at: str
    detail: str | None
    space_bytes: int
    title: str
    media_type: str
    tmdb_id: int | None
    tvdb_id: int | None
    season_number: int | None
    plex_rating_key: str | None = None


@dataclass(frozen=True)
class TitleFacts:
    """What a title in a disk's line is shown with."""

    added_at: str | None
    last_watched_at: str | None
    plex_rating_key: str | None
    #: When a copy of it was last looked for, None when never or not found.
    copy_found_at: str | None


@dataclass(frozen=True)
class NoticeRow:
    disk_key: str
    kind: str
    detail: str | None
    need_bytes: int | None
    for_title: str | None
    updated_at: str | None
    #: The downloads waiting on the disk, as JSON objects of title, kind and need.
    held: str | None = None
    #: On a limit notice, the size of the next title to go when it is over a day's limit.
    next_bytes: int | None = None


@dataclass(frozen=True)
class PrunedPlace:
    """What was kept of people's watching of an evicted title."""

    last_watched_at: str | None
    #: Minutes in where the person asking was part-way; None when they were not.
    minutes_in: int | None


def fetch_redownload_audit_rows(conn: sqlite3.Connection) -> list[RedownloadAuditRow]:
    """Return recent audit_log entries for ``re_downloaded`` and ``downloaded`` actions.

    Bounded to the last `_REDOWNLOAD_WINDOW_DAYS` days so the storage
    panel does not load an ever-growing audit_log into memory. ``created_at``
    is stored as ISO-8601 UTC, so the lexicographic ``>`` comparison is a
    correct chronological cutoff.
    """
    cutoff = (now_utc() - timedelta(days=_REDOWNLOAD_WINDOW_DAYS)).isoformat()
    rows = conn.execute(
        "SELECT media_item_id, created_at FROM audit_log "
        "WHERE action IN ('re_downloaded', 'downloaded') AND created_at > ?",
        (cutoff,),
    ).fetchall()
    return [
        RedownloadAuditRow(
            media_item_id=row["media_item_id"] or "",
            created_at=row["created_at"],
        )
        for row in rows
    ]


def fetch_evicted(conn: sqlite3.Connection, since: str, *, limit: int = -1) -> list[EvictedRow]:
    """Return the titles evicted since *since* (an ISO timestamp), newest first, up to *limit*.

    A title an admin deleted is a ``deleted`` row and is not among them.
    """
    rows = conn.execute(
        """
        SELECT al.id, al.media_item_id, al.created_at, al.detail, al.space_reclaimed_bytes,
               dm.title, dm.media_type, dm.tmdb_id, dm.tvdb_id, dm.season_number
        FROM audit_log al
        JOIN deleted_media dm ON dm.audit_id = al.id
        WHERE al.action = 'evicted' AND al.created_at >= ?
        ORDER BY al.created_at DESC, al.id DESC
        LIMIT ?
        """,
        (since, limit),
    ).fetchall()
    return [
        EvictedRow(
            audit_id=r["id"],
            media_item_id=r["media_item_id"] or "",
            created_at=r["created_at"],
            detail=r["detail"],
            space_bytes=r["space_reclaimed_bytes"] or 0,
            title=r["title"],
            media_type=r["media_type"],
            tmdb_id=r["tmdb_id"],
            tvdb_id=r["tvdb_id"],
            season_number=r["season_number"],
        )
        for r in rows
    ]


def fetch_last_evicted(conn: sqlite3.Connection) -> EvictedRow | None:
    """Return the latest eviction, or None when there has been none."""
    found = fetch_evicted(conn, "", limit=1)
    return found[0] if found else None


def fetch_evicted_progress(conn: sqlite3.Connection, detail: str, since: str) -> tuple[int, int]:
    """Return how many titles, and how many bytes, were evicted for *detail* since *since*."""
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(space_reclaimed_bytes), 0) FROM audit_log "
        "WHERE action = 'evicted' AND detail = ? AND created_at >= ?",
        (detail, since),
    ).fetchone()
    return int(row[0]), int(row[1])


def fetch_title_facts(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, TitleFacts]:
    """Return what each of the library titles *ids* is shown with."""
    wanted = list(dict.fromkeys(ids))
    out: dict[str, TitleFacts] = {}
    # A film back from an eviction counts the place set aside while it was away.
    set_aside = set_aside_film_watches(conn) if wanted else {}
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start : start + _CHUNK]
        # rationale: only "?" placeholders are interpolated; every value is bound
        rows = conn.execute(  # nosec B608
            "SELECT mi.id, mi.added_at, mi.last_watched_at, mi.plex_rating_key,"
            " (SELECT MAX(wp.credited_at) FROM watch_progress wp"
            "   WHERE wp.media_item_id = mi.id) AS credited_at,"
            " CASE WHEN cc.found = 1 THEN cc.checked_at END AS found_at"
            " FROM media_items mi LEFT JOIN copy_checks cc ON cc.media_item_id = mi.id"
            f" WHERE mi.id IN ({','.join('?' * len(chunk))})",
            chunk,
        )
        for r in rows:
            out[r["id"]] = TitleFacts(
                r["added_at"],
                _latest(r["last_watched_at"], r["credited_at"], set_aside.get(r["id"])),
                r["plex_rating_key"],
                r["found_at"],
            )
    return out


def _latest(*stamps: str | None) -> str | None:
    """The latest of the ISO timestamps *stamps* that can be read, else None."""
    best: str | None = None
    best_at = None
    for stamp in stamps:
        at = parse_iso_utc(stamp)
        if at is not None and (best_at is None or at > best_at):
            best, best_at = stamp, at
    return best


class Held(NamedTuple):
    """An item as the question before a delete names it: a season, or a film with no season."""

    id: str
    season: int | None
    bytes: int


def fetch_delete_question(
    conn: sqlite3.Connection, media_id: str | None, show_rating_key: str | None
) -> list[Held]:
    """Return the seasons the library holds of a show, or, with no *show_rating_key*, the item
    *media_id*; none of what has left."""
    column, value = ("show_rating_key", show_rating_key) if show_rating_key else ("id", media_id)
    # rationale: *column* is one of two names written here; the value is bound
    rows = conn.execute(  # nosec B608
        "SELECT id, season_number, file_size_bytes FROM media_items"
        f" WHERE {column} = ? AND unlisted = 0 AND {not_evicted()} ORDER BY season_number",
        (value,),
    )
    return [Held(r["id"], r["season_number"], r["file_size_bytes"] or 0) for r in rows]


def fetch_pruned_places(
    conn: sqlite3.Connection, media_ids: Sequence[str], username: str
) -> dict[str, PrunedPlace]:
    """Return, for each evicted title with progress set aside, its last watch and *username*'s place."""
    out: dict[str, PrunedPlace] = {}
    wanted = list(dict.fromkeys(media_ids))
    for start in range(0, len(wanted), _CHUNK):
        chunk = wanted[start : start + _CHUNK]
        marks = ",".join("?" * len(chunk))
        # rationale: only "?" placeholders are interpolated; every value is bound
        rows = conn.execute(  # nosec B608
            "SELECT media_item_id, username, position_s, watched, credited_at, updated_at"
            f" FROM pruned_progress WHERE media_item_id IN ({marks})"
            " ORDER BY updated_at DESC",
            chunk,
        ).fetchall()
        for r in rows:
            have = out.get(r["media_item_id"])
            last = _latest(have.last_watched_at if have else None, r["credited_at"])
            minutes = have.minutes_in if have else None
            if (
                minutes is None
                and r["username"] == username
                and not r["watched"]
                and (r["position_s"] or 0) >= 60
            ):
                minutes = int(r["position_s"] // 60)
            out[r["media_item_id"]] = PrunedPlace(last, minutes)
    return out


def fetch_notices(conn: sqlite3.Connection) -> list[NoticeRow]:
    """Return what the evictor tells the admin, one row per disk, and the one for downloads
    whose disk cannot be told, ordered by disk."""
    rows = conn.execute(
        "SELECT disk_key, kind, detail, need_bytes, for_title, updated_at, held, next_bytes "
        "FROM eviction_notices ORDER BY disk_key"
    ).fetchall()
    return [
        NoticeRow(
            r["disk_key"],
            r["kind"],
            r["detail"],
            r["need_bytes"],
            r["for_title"],
            r["updated_at"],
            r["held"],
            r["next_bytes"],
        )
        for r in rows
    ]


class StorageMark(NamedTuple):
    """Stands for what the storage figures are made from, the disks and what was watched aside."""

    settings: tuple[object, ...]
    #: Another once a title came, went or was kept, and once a notice of them changed.
    moved: tuple[object, ...]
    last_line: int  #: the newest line of the history
    #: Titles too new to be evicted: fewer as each passes its day, which changes no row.
    arrived: int


def storage_mark(conn: sqlite3.Connection, *settings: object) -> StorageMark:
    """The mark as it is now, *settings* being those read elsewhere."""
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE key IN ('disk_thresholds', 'plex_libraries',"
        " 'plex_url', 'scan_timezone') ORDER BY key"
    )
    *counts, last_line, arrived = conn.execute(
        "SELECT (SELECT COUNT(*) FROM media_items), (SELECT SUM(file_size_bytes) FROM media_items),"
        " (SELECT SUM(unlisted) FROM media_items),"
        " (SELECT COUNT(*) FROM scheduled_actions), (SELECT MAX(id) FROM scheduled_actions),"
        " (SELECT COUNT(*) FROM kept_shows), (SELECT MAX(id) FROM kept_shows),"
        " (SELECT MAX(audit_id) FROM eviction_facts), (SELECT MAX(id) FROM audit_log),"
        " (SELECT COUNT(*) FROM media_items WHERE added_at > ?)",
        ((now_utc() - ARRIVED_TODAY_FOR).isoformat(),),
    ).fetchone()
    return StorageMark(
        (*settings, *(tuple(row) for row in rows), read_meta(conn, "upgrade_notice")),
        (*counts, *fetch_notices(conn)),
        last_line or 0,
        arrived,
    )


def last_press(conn: sqlite3.Connection, username: str) -> int:
    """The newest line of the history that *username* made, 0 for none: a delete, a keep or an
    eviction asked for, not a sign-in or the like. More allowed today counts whoever allowed it,
    so nobody is offered it again by figures from before."""
    row = conn.execute(
        "SELECT MAX(COALESCE((SELECT id FROM audit_log WHERE actor = ? AND action NOT LIKE 'sec:%'"
        " ORDER BY id DESC LIMIT 1), 0),"
        " COALESCE((SELECT MAX(id) FROM audit_log WHERE action = 'eviction_allowed'), 0))",
        (username,),
    ).fetchone()
    return int(row[0])


def read_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row["value"]


def mark_upgrade_notice_seen(conn: sqlite3.Connection) -> bool:
    """Mark the one-time upgrade notice seen; False when there was none waiting."""
    with conn:
        cursor = conn.execute(
            "UPDATE eviction_meta SET value = 'seen' WHERE key = 'upgrade_notice' "
            "AND value = 'pending'"
        )
    return cursor.rowcount == 1


def fetch_deletions_called_off(conn: sqlite3.Connection) -> int:
    """Return how many scheduled deletions the upgrade called off."""
    row = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'deletions_called_off' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    try:
        return int(row["detail"]) if row else 0
    except (TypeError, ValueError):
        return 0


def fetch_media_type_sizes(conn: sqlite3.Connection) -> dict[str, int]:
    """Return what the library holds of each media type, in bytes."""
    rows = conn.execute(
        "SELECT media_type, SUM(file_size_bytes) AS total FROM media_items GROUP BY media_type"
    ).fetchall()
    return {r["media_type"]: int(r["total"] or 0) for r in rows}


def sum_reclaimed_bytes(conn: sqlite3.Connection) -> int:
    # A failed delete holds the bytes of the files that went before it failed.
    row = conn.execute(
        "SELECT SUM(space_reclaimed_bytes) AS total FROM audit_log "
        "WHERE action IN ('deleted', 'evicted', 'delete_failed')"
    ).fetchone()
    return int(row["total"] or 0)


@dataclass(frozen=True)
class ReclaimedWeek:
    week: str
    reclaimed_bytes: int


def fetch_reclaimed_chart(conn: sqlite3.Connection, *, limit: int) -> list[ReclaimedWeek]:
    rows = conn.execute(
        """
        SELECT
            date(created_at, '-6 days', 'weekday 1') AS week_start,
            SUM(space_reclaimed_bytes)     AS reclaimed_bytes
        FROM audit_log
        WHERE action IN ('deleted', 'evicted', 'delete_failed')
          AND space_reclaimed_bytes IS NOT NULL
        GROUP BY week_start
        ORDER BY week_start DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    # Grouped by the Monday that starts each ISO week, so the New Year week is
    # one bucket; the label is the ISO year-week of that Monday.
    return [
        ReclaimedWeek(
            week="{}-W{:02d}".format(*date.fromisoformat(r["week_start"]).isocalendar()[:2]),
            reclaimed_bytes=int(r["reclaimed_bytes"] or 0),
        )
        for r in rows
        if r["week_start"] is not None
    ]


__all__ = [
    "EvictedRow",
    "Held",
    "NoticeRow",
    "PrunedPlace",
    "ReclaimedWeek",
    "RedownloadAuditRow",
    "StorageMark",
    "TitleFacts",
    "fetch_delete_question",
    "fetch_deletions_called_off",
    "fetch_evicted",
    "fetch_evicted_progress",
    "fetch_last_evicted",
    "fetch_media_type_sizes",
    "fetch_notices",
    "fetch_pruned_places",
    "fetch_reclaimed_chart",
    "fetch_redownload_audit_rows",
    "fetch_title_facts",
    "last_press",
    "mark_upgrade_notice_seen",
    "read_meta",
    "storage_mark",
    "sum_reclaimed_bytes",
]
