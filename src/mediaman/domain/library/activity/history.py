"""The history behind Activity's periods: points kept at four steps, each averaged from the
finer one, and dropped once older than its step is kept for. The table never holds more than
about 3,400 rows.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import sqlite3
from collections.abc import Iterable, Sequence

logger = logging.getLogger(__name__)

Point = dict[str, object]

# (tier, seconds between points, seconds kept)
TIERS: tuple[tuple[int, int, int], ...] = (
    (0, 15, 3600),
    (1, 60, 24 * 3600),
    (2, 600, 7 * 24 * 3600),
    (3, 3600, 30 * 24 * 3600),
)
STEP = TIERS[0][1]
# Seconds between readings while nobody has the tab open.
IDLE_STEP = 60
# The tier each period reads, how far back it goes, and the width of its buckets: at most
# about 240 a period, each a whole number of the tier's steps. An hour's buckets are a step
# of 30 s, and a bucket between two readings a minute apart takes the earlier one's figures.
PERIODS: dict[str, tuple[int, int, int]] = {
    "1h": (0, 3600, 30),
    "24h": (1, 24 * 3600, 360),
    "7d": (3, 7 * 24 * 3600, 3600),
    "30d": (3, 30 * 24 * 3600, 3 * 3600),
}
_FIGURES = ("down", "up", "dl", "watch", "mm", "cpu", "mem_pct", "plex_mem_pct")


def _mean(values: Iterable[object]) -> float | None:
    known = [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
    return sum(known) / len(known) if known else None


def _first(point: Point) -> float:
    """When the first reading behind *point* was taken."""
    first = point.get("first", point.get("at"))
    return float(first) if isinstance(first, int | float) else math.inf


def average(points: Sequence[Point]) -> Point:
    """One point standing for *points*: each figure the mean of those that know it."""
    out: Point = {k: _mean(p.get(k) for p in points) for k in _FIGURES}
    out["at"] = _mean(p.get("at") for p in points)
    # When the first of them was taken: a coarser point is kept at the start of its step.
    out["first"] = min(_first(p) for p in points)
    names: list[str] = []
    for p in points:
        apps = p.get("apps")
        if isinstance(apps, dict):
            names.extend(n for n in apps if n not in names)
    apps_out: dict[str, list[float | None]] = {}
    for name in names:
        pairs = []
        for p in points:
            apps = p.get("apps")
            pair = apps.get(name) if isinstance(apps, dict) else None
            if isinstance(pair, list) and len(pair) == 2:
                pairs.append(pair)
        apps_out[name] = [_mean(pair[0] for pair in pairs), _mean(pair[1] for pair in pairs)]
    out["apps"] = apps_out
    return out


def _encode(point: Point) -> str:
    return json.dumps({k: v for k, v in point.items() if k != "at"}, separators=(",", ":"))


def _decode(at: int, data: str) -> Point | None:
    try:
        point = json.loads(data)
    except ValueError:
        return None
    if not isinstance(point, dict):
        return None
    point["at"] = at
    return point


def rows(
    conn: sqlite3.Connection, tier: int, start: float, end: float | None = None
) -> list[Point]:
    sql = "SELECT at, data FROM activity_samples WHERE tier=? AND at>=?"
    args: list[object] = [tier, int(start)]
    if end is not None:
        sql += " AND at<?"
        args.append(int(end))
    out = []
    for at, data in conn.execute(sql + " ORDER BY at", args):
        point = _decode(at, data)
        if point is not None:
            out.append(point)
    return out


def store(conn: sqlite3.Connection, point: Point, at: float) -> bool:
    """Keep *point* as a point of the finest step, average each whole step not yet averaged
    into the next, and drop what is older than each step keeps. Returns False when a point was kept
    less than a step ago, so no more than one is kept a step."""
    now = int(at)
    last = conn.execute("SELECT MAX(at) FROM activity_samples WHERE tier=0").fetchone()[0]
    if last is not None and 0 <= now - last < STEP * 2 / 3:
        return False
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO activity_samples (tier, at, data) VALUES (0, ?, ?)",
            (now, _encode(point)),
        )
        for (finer, _, _), (tier, step, _) in itertools.pairwise(TIERS):
            # Every step ended since the newest one kept, not only the last: readings that
            # stopped for a while left steps before the pause that were never rolled up.
            newest = conn.execute(
                "SELECT MAX(at) FROM activity_samples WHERE tier=?", (tier,)
            ).fetchone()[0]
            ended = now // step * step
            groups: dict[int, list[Point]] = {}
            for p in rows(conn, finer, 0 if newest is None else newest + step, ended):
                groups.setdefault(int(p["at"]) // step * step, []).append(p)  # type: ignore[call-overload]
            for at in sorted(groups):
                conn.execute(
                    "INSERT OR IGNORE INTO activity_samples (tier, at, data) VALUES (?, ?, ?)",
                    (tier, at, _encode(average(groups[at]))),
                )
        for tier, _, keep in TIERS:
            conn.execute("DELETE FROM activity_samples WHERE tier=? AND at<?", (tier, now - keep))
    return True


def _steps(conn: sqlite3.Connection, tier: int, start: int, last: int) -> list[Point]:
    """The points of *tier* from *start*, and after them those of its steps not ended by
    the *last* reading kept, made from the finer steps just as they will be kept."""
    found = rows(conn, tier, start)
    if tier == 0:
        return found
    step = TIERS[tier][1]
    groups: dict[int, list[Point]] = {}
    for p in _steps(conn, tier - 1, max(start, last // step * step), last):
        groups.setdefault(int(p["at"]) // step * step, []).append(p)  # type: ignore[call-overload]
    return found + [{**average(groups[at]), "at": at} for at in sorted(groups)]


def period(conn: sqlite3.Connection, name: str, now: float) -> list[Point]:
    """The points of a period, oldest first, one a bucket of the period's step: each bucket
    covers a fixed stretch of time whatever *now* is, so a bucket once whole keeps its values.
    A bucket the readings have not yet passed is marked partial. One with no reading takes the
    figures before it when the readings around it are no further apart than two idle steps (the
    hour, read once a minute); a longer gap is left out."""
    tier, span, step = PERIODS[name]
    last = conn.execute("SELECT MAX(at) FROM activity_samples WHERE tier=0").fetchone()[0]
    last = int(now if last is None else last)
    start = math.ceil((now - span) / step) * step
    buckets: dict[int, list[Point]] = {}
    for p in _steps(conn, tier, start, last):
        buckets.setdefault(int(p["at"]) // step * step, []).append(p)  # type: ignore[call-overload]
    out: list[Point] = []
    for at in sorted(buckets):
        if tier == 0 and out and step < at - out[-1]["at"] <= 2 * IDLE_STEP:  # type: ignore[operator]
            out += [{**out[-1], "at": b} for b in range(int(out[-1]["at"]) + step, at, step)]  # type: ignore[call-overload]
        point = {**average(buckets[at]), "at": at}
        if at + step > last:
            point["partial"] = True
        out.append(point)
    return out


def since(conn: sqlite3.Connection) -> int | None:
    """When the oldest reading kept was taken."""
    first = math.inf
    for tier, _, _ in TIERS:
        row = conn.execute(
            "SELECT at, data FROM activity_samples WHERE tier=? ORDER BY at LIMIT 1", (tier,)
        ).fetchone()
        point = _decode(row[0], row[1]) if row else None
        if point is not None:
            first = min(first, _first(point))
    return int(first) if first != math.inf else None
