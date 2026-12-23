"""Whether an upgrade nobody asked for may be sent, whether the sweep, the feed or a retry of a
failed download found the release.

What a person asks for, and what brings a missing episode or movie without replacing a file,
is never held back. The right copy of an episode whose file is another show's is, for want of room:
sent into the space eviction keeps free, it would be taken back before a title goes. But where
copies a person asked for in place of a file keep turning out to be only parts of it, no more
follow until they ask again.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES, unsure
from mediaman.domain.engine.decide.types import Candidate, TitleContext, Unit
from mediaman.domain.engine.library import presence
from mediaman.domain.engine.library.namesakes import NOT_THERE_SQL
from mediaman.domain.engine.state import LET_GO_SQL, TRIED_ANOTHER, cancel_grab
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.incoming import _by_path

if TYPE_CHECKING:
    from mediaman.domain.engine.search.space import Rooms

GB = 1024**3
#: The ``engine_meta`` key of the library folders whose upgrades wait for room.
_WAITING = "upgrades_waiting"
#: After this many copies of a movie or season have failed, its upgrades wait: one film's
#: were fetched a dozen times over.
FAILED_COPIES = 3
TRY_AGAIN_AFTER = timedelta(days=3)
#: Why one is held back that would take the space eviction keeps free.
NO_SPARE_ROOM = "it would leave a disk it goes through too little free space"
#: Why a better copy was taken back.
MADE_WAY = "its room was needed for something wanted"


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
    return None if only_way else short_of_room(conn, unit, size)


def short_of_room(conn: sqlite3.Connection, unit: Unit, size: int) -> str | None:
    """Why *size* bytes for *unit* do not go into the room left beyond what is kept free, or None
    when they do."""
    if not size:
        return "its size is not known"
    if size > (spare_room(conn, unit) or 0):
        return NO_SPARE_ROOM
    return None


def spare_room(conn: sqlite3.Connection, unit: Unit) -> int | None:
    """The size of the largest release of the title that no other title would go for; None without
    a library folder."""
    return _rooms(conn).for_title(unit)


def room_for(
    conn: sqlite3.Connection,
    ctx: TitleContext,
    free: int | None,
    spared: Collection[tuple[int | None, str]] = (),
) -> Callable[[Candidate], int | None]:
    """Tells how much a release for *ctx* may count on: all that is *free*, or for one of the posts
    *spared*, or that may be another title's, only what no title would go for. The disks are read
    once, and only for such a one."""
    spare: list[int] = []

    def room(candidate: Candidate) -> int | None:
        if free is None or not (
            (candidate.indexer_id, candidate.guid) in spared or unsure(candidate, ctx)
        ):
            return free
        if not spare:
            spare.append((spare_room(conn, ctx.unit) or 0) + MIN_FREE_AFTER_BYTES)
        return min(free, spare[0])

    return room


def with_another_shows_file(conn: sqlite3.Connection, episodes: Iterable[int]) -> frozenset[int]:
    """Those of *episodes* whose file is to be replaced, as a person says, be it another show's or
    in a language nobody asked for: there still is one, so the right copy waits for spare room."""
    held = tuple(episodes)
    rows = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT e.id FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"  # nosec B608
        f" WHERE f.id IN ({NOT_THERE_SQL}) AND e.id IN ({', '.join('?' * len(held))})",
        held,
    )
    return frozenset(row[0] for row in rows)


def is_spared(conn: sqlite3.Connection, episodes: Collection[int]) -> bool:
    """Whether no title goes for a release of these *episodes*, whoever started its search, but where
    a person picked that very one: it takes the place of a file marked for replacement, and fewer
    than half of the episodes have no file. ``reads.unasked_upgrades`` asks the same of one on its
    way."""
    if not with_another_shows_file(conn, episodes):
        return False
    held = tuple(episodes)
    (lacking,) = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL"  # nosec B608
        f" AND id IN ({', '.join('?' * len(held))})",
        held,
    ).fetchone()
    return bool(2 * lacking < len(held))


def sweep_passes_over(conn: sqlite3.Connection, now: datetime) -> Callable[[Unit], bool]:
    """Tells whether the sweep is to leave a unit be, since no upgrade would be sent for it now:
    a disk it would go through is away or has no space to spare, or too many of its copies have
    failed lately."""
    rooms = _rooms(conn)

    def passes_over(unit: Unit) -> bool:
        if unit.season in _failing_seasons(conn, unit, now):
            return True
        return (rooms.for_title(unit) or 0) <= 0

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
        f" g.origin = 'upgrade' AND g.asked = 1 AND ({KEPT_SQL} OR {LET_GO_SQL}"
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
        f" AND (g.state = 'failed' AND g.our_fault = 0 OR {KEPT_SQL} OR {LET_GO_SQL})"
        " AND g.client_job_id IS NOT NULL"
        " AND g.state_since > COALESCE((SELECT a.reset_at FROM engine_wanted_attempts a"
        "  WHERE a.kind = g.kind AND a.title_id = g.title_id"
        "  AND a.season_number = COALESCE(e.season_number, -1)), '')"
        " GROUP BY e.season_number"
        " HAVING COUNT(DISTINCT g.id) >= ? AND MAX(g.state_since) > ?",
        (unit.kind, unit.title_id, FAILED_COPIES, (now - TRY_AGAIN_AFTER).isoformat()),
    )
    return {row[0] for row in rows}


def _rooms(conn: sqlite3.Connection) -> Rooms:
    """What an upgrade may still take on each disk its download goes through, beyond what must
    stay free there: what eviction keeps, so that an upgrade never has a title evicted for it."""
    # Imported here: what this reads through leads back to the search queue, which imports this.
    from mediaman.domain.engine.search.space import Rooms

    cfg = read_eviction_config(conn)
    evicts = cfg.mode == "on"
    keep = cfg.keep_free_gb * GB if evicts else MIN_FREE_AFTER_BYTES
    disks = library_disks(conn) if evicts else []

    def kept(folder: str) -> int | None:
        disk = _by_path(f"{folder}/-", disks)
        return keep if disk is None or disk.trusted else None

    return Rooms(conn, kept=kept, upgrade=True)


def take_back(conn: sqlite3.Connection, ref: str, now: datetime) -> bool:
    """Stop the upgrade *ref*, whose room something wanted needs; False when it is past that. The
    watcher takes its job out of the client, and the sweep looks for it again once there is room."""
    grab = conn.execute("SELECT id FROM engine_grabs WHERE tracking_id = ?", (ref,)).fetchone()
    return grab is not None and cancel_grab(conn, grab[0], now.isoformat(), error=MADE_WAY)


def made_way(conn: sqlite3.Connection, refs: Collection[str]) -> list[str]:
    """The releases of those of the stopped downloads *refs* that gave up their room."""
    marks = ", ".join("?" for _ in refs)
    rows = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT release_title FROM engine_grabs WHERE last_error = ?"  # nosec B608
        f" AND tracking_id IN ({marks}) ORDER BY id",
        (MADE_WAY, *refs),
    )
    return [row[0] for row in rows]


def make_way(conn: sqlite3.Connection, now: datetime) -> None:
    """Take back the upgrades nobody asked for that have not begun and whose room is now wanted
    for something else, so that none starts into it."""
    from mediaman.domain.engine.live.reads import unasked_upgrades

    upgrades = unasked_upgrades(conn)
    rooms = _rooms(conn) if upgrades else None
    for _, ref in upgrades:
        if rooms and ref in rooms.idle and rooms.withdraw(ref):
            take_back(conn, ref, now)


def note_waiting(conn: sqlite3.Connection) -> None:
    """Keep which libraries' upgrades wait for room, for ``upgrades_waiting``. It reads the
    disks, so it is noted as searches are queued and not each time it is asked."""
    roots = conn.execute("SELECT path, kind FROM engine_root_folders ORDER BY id").fetchall()
    rooms = _rooms(conn) if roots else None
    away = presence.away(conn)  # told of as that, and not as full
    full = [
        row["path"]
        for row in roots
        if row["path"] not in away and rooms and rooms.into(row["path"], row["kind"]) <= 0
    ]
    if json.dumps(full) != json.dumps(upgrades_waiting(conn)):
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
                (_WAITING, json.dumps(full)),
            )


def upgrades_waiting(conn: sqlite3.Connection) -> list[str]:
    """The library folders no upgrade is sent for now, as a disk its download goes through has
    no more free than must stay so."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_WAITING,)).fetchone()
    return list(json.loads(row[0])) if row else []
