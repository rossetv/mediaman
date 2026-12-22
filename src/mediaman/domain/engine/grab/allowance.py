"""Whether an upgrade nobody asked for may be sent, whether the sweep, the feed or a retry of a
failed download found the release.

What a person asks for, and what brings a missing episode or movie without replacing a file,
is never held back. But where copies a person asked for in place of a file keep turning out to be
only parts of it, no more follow until they ask again.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta

from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import presence
from mediaman.domain.engine.state import TRIED_ANOTHER
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.incoming import _by_path

GB = 1024**3
#: After this many copies of a movie or season have failed, its upgrades wait: one film's
#: were fetched a dozen times over.
FAILED_COPIES = 3
TRY_AGAIN_AFTER = timedelta(days=3)


def held_back(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: tuple[int, ...],
    size: int,
    now: datetime,
    *,
    only_way: bool,
) -> str | None:
    """Why an upgrade of *size* bytes for *slots* of *unit* is not to be sent now, or None
    when it may. With *only_way* it alone brings something missing: the disk then does not hold
    it, but failed copies still do, so that it is not fetched over and over."""
    seasons: set[int | None] = {None}
    if unit.kind == "tv":
        marks = ", ".join("?" * len(slots))
        seasons = {
            row[0]
            for row in conn.execute(
                f"SELECT season_number FROM engine_episodes WHERE id IN ({marks})", slots
            )
        }
    if seasons & _failing_seasons(conn, unit, now):
        return "too many of its copies have failed lately"
    if only_way:
        return None
    if not size:
        return "its size is not known"
    spare = _spare_space(conn)(unit)
    if spare is None:
        return "the free space on its disk cannot be read"
    if size > spare:
        return "it would leave its disk too little free space"
    return None


def sweep_passes_over(conn: sqlite3.Connection, now: datetime) -> Callable[[Unit], bool]:
    """Tells whether the sweep is to leave a unit be, since no upgrade would be sent for it now:
    its disk is away or has no space to spare, or too many of its copies have failed lately."""
    spare_space = _spare_space(conn)
    away = presence.titles_away(conn)

    def passes_over(unit: Unit) -> bool:
        if (unit.kind, unit.title_id) in away:
            return True
        if unit.season in _failing_seasons(conn, unit, now):
            return True
        spare = spare_space(unit)
        return spare is None or spare <= 0

    return passes_over


def kept_enough(conn: sqlite3.Connection, unit: Unit) -> frozenset[int]:
    """The episodes of the unit's title (or the movie) that had enough copies a person asked for in
    place of a file kept as only a part of it, since they last asked: no more are fetched until
    they ask again. One just found to be a part is not held yet, so its failure counts."""
    # Imported here: the import and the grabber lead back to this.
    from mediaman.domain.engine.failures import NOTHING_TO_IMPORT
    from mediaman.domain.engine.grab.grabber import PRESS_PRIORITY
    from mediaman.domain.engine.importing.run import KEPT_SQL

    rows = conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) AS slot,"
        f" g.origin = 'upgrade' AND g.asked = 1 AND ({KEPT_SQL}"
        "  OR g.state = 'failed' AND COALESCE(g.last_error, '') = ?) AS part,"
        " g.state = 'imported' OR g.priority = ? OR COALESCE(g.last_error, '') LIKE ? AS begins"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " WHERE g.kind = ? AND g.title_id = ? ORDER BY g.id DESC",
        (NOTHING_TO_IMPORT, PRESS_PRIORITY, f"{TRIED_ANOTHER}%", unit.kind, unit.title_id),
    )
    parts: Counter[int] = Counter()
    begun: set[int] = set()
    for row in rows:
        if row["slot"] not in begun:
            parts[row["slot"]] += row["part"]
        if row["begins"]:
            begun.add(row["slot"])
    return frozenset(slot for slot, found in parts.items() if found >= FAILED_COPIES)


def _failing_seasons(conn: sqlite3.Connection, unit: Unit, now: datetime) -> set[int | None]:
    """The seasons of the unit's title (None for a movie) whose upgrades wait: enough copies
    that reached the download client have failed for their own fault since the last import,
    the latest of them lately. One whose video is kept for a person, as only a part of a film,
    failed too."""
    # Imported here: the import leads back to the search queue, which imports this.
    from mediaman.domain.engine.importing.run import KEPT_SQL

    rows = conn.execute(
        "SELECT e.season_number FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.kind = ? AND g.title_id = ? AND g.origin = 'upgrade' AND g.asked = 0"
        f" AND (g.state = 'failed' AND g.our_fault = 0 OR {KEPT_SQL})"
        " AND g.client_job_id IS NOT NULL"
        " AND g.state_since > COALESCE((SELECT a.reset_at FROM engine_wanted_attempts a"
        "  WHERE a.kind = g.kind AND a.title_id = g.title_id"
        "  AND a.season_number = COALESCE(e.season_number, -1)), '')"
        " GROUP BY e.season_number"
        " HAVING COUNT(DISTINCT g.id) >= ? AND MAX(g.state_since) > ?",
        (unit.kind, unit.title_id, FAILED_COPIES, (now - TRY_AGAIN_AFTER).isoformat()),
    )
    return {row[0] for row in rows}


def _spare_space(conn: sqlite3.Connection) -> Callable[[Unit], int | None]:
    """Tells how many bytes an upgrade for a unit may still take: what its disk has free, less
    the downloads under way to it and what must stay free there (what eviction keeps, so that
    an upgrade never has a title evicted for it); None when that cannot be read. Each disk is
    read once, however many units are asked about."""
    # Imported here: what these read through leads back to the search queue, which imports this.
    from mediaman.domain.engine.live.reads import landing_by_disk
    from mediaman.domain.engine.search.space import free_bytes_for

    cfg = read_eviction_config(conn)
    evicts = cfg.mode == "on"
    keep = cfg.keep_free_gb * GB if evicts else MIN_FREE_AFTER_BYTES
    disks = library_disks(conn) if evicts else []
    # Movies and shows can share a disk, so what heads to any of its folders counts.
    heading = [
        (_by_path(landing.folder, disks), landing.bytes)
        for landings in (landing_by_disk(conn).values() if disks else ())
        for landing in landings
    ]
    by_root: dict[int, int | None] = {}

    def spare(unit: Unit) -> int | None:
        table = "engine_movies" if unit.kind == "movie" else "engine_series"
        row = conn.execute(
            f"SELECT r.id, r.path, t.path FROM {table} t JOIN engine_root_folders r"
            " ON r.id = t.root_folder_id WHERE t.id = ?",
            (unit.title_id,),
        ).fetchone()
        if row is None:
            return None
        disk = _by_path(os.path.join(row[1], row[2] or ""), disks) if disks else None
        if disk is None:
            if row[0] not in by_root:
                by_root[row[0]] = free_bytes_for(conn, unit)
            free = by_root[row[0]]
        elif disk.trusted:
            free = disk.free_bytes - sum(size for other, size in heading if other == disk)
        else:
            free = None
        return None if free is None else free - keep

    return spare
