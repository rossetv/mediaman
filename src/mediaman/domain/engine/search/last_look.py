"""When a title was last looked for, and why what that search saw was not taken.

Read from the releases the search kept, which go after ``runner.CANDIDATES_KEPT``: from then
on only the time of it is known.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from mediaman.domain.engine.api import Kind
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import PROFILE_RULES, Reason
from mediaman.domain.engine.live.reads import chunks
from mediaman.domain.engine.search.runner import _NOT_THIS_TITLE
from mediaman.shared.time import parse_iso_utc

#: How a search ends that heard from no indexer, or was cut short.
_NO_LOOK = (
    "unavailable", "daily_limit", "error", "nothing_wanted", "unknown_title", "no_profile",
    search_state.EVICTED, search_state.NOT_WANTED, search_state.INTERRUPTED, search_state.FAILED,
)  # fmt: skip
#: What a refusal is called, the first of two as common winning.
_WHY = {
    **dict.fromkeys(PROFILE_RULES, "rules"),
    Reason.GROUP_DOUBT: "refused",
    Reason.SEASON_DOUBT: "refused",
    Reason.BLOCKLISTED: "refused",
    Reason.REPOST: "refused",
    Reason.LIKE_A_WRONG_ONE: "refused",
    Reason.DEAD_GROUP: "refused",
    Reason.NO_SPACE: "room",
    Reason.NO_SPARE_ROOM: "room",
    Reason.NOT_AIRED: "not_aired",
}
_ORDER = (*dict.fromkeys(_WHY.values()), "other")


@dataclass(frozen=True)
class Seen:
    #: How many releases of the title, or of the season, the search saw.
    n: int
    #: What kept most of them out: rules, refused (it failed before), room, not_aired or other.
    why: str


@dataclass(frozen=True)
class LastLook:
    at: datetime
    #: None when it saw none, or what it saw is no longer kept.
    seen: Seen | None = None


def last_looks(
    conn: sqlite3.Connection, kind: Kind, title_id: int, now: datetime
) -> dict[int | None, LastLook]:
    """The last finished search of the title, by the season it was for, None for a movie.
    *title_id* is the engine's own row id."""
    jobs = {
        r["season_number"]: r
        for r in conn.execute(
            "SELECT id, season_number, started_at FROM engine_search_jobs"
            " WHERE kind = ? AND title_id = ? AND started_at IS NOT NULL"
            " AND finished_at IS NOT NULL"
            f" AND COALESCE(outcome, 'error') NOT IN ({', '.join('?' for _ in _NO_LOOK)})"
            " ORDER BY finished_at, id",
            (kind, title_id, *_NO_LOOK),
        )
    }
    seen: Counter[int] = Counter()
    whys: dict[int, Counter[str]] = defaultdict(Counter)
    for chunk in chunks([r["id"] for r in jobs.values()]):
        for r in conn.execute(
            "SELECT search_job_id AS job, rejection, COUNT(*) AS n FROM engine_release_candidates"
            f" WHERE search_job_id IN ({', '.join('?' for _ in chunk)}) AND expires_at > ?"
            " GROUP BY search_job_id, rejection",
            (*chunk, now.isoformat()),
        ):
            reasons = {x["reason"] for x in json.loads(r["rejection"] or "[]")}
            if reasons & _NOT_THIS_TITLE:
                continue
            seen[r["job"]] += r["n"]
            for name in {_WHY.get(reason, "other") for reason in reasons}:
                whys[r["job"]][name] += r["n"]
    found: dict[int | None, LastLook] = {}
    for season, job in jobs.items():
        at = parse_iso_utc(job["started_at"])
        if at is None:
            continue
        n, counts = seen[job["id"]], whys[job["id"]]
        most = max(_ORDER, key=counts.__getitem__) if counts else "other"
        found[season] = LastLook(at, Seen(n, most) if n else None)
    return found
