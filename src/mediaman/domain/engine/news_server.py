"""Whether NZBGet's news server account is at fault rather than what is downloaded.

An account that has lapsed or is refused shows in two ways. Either NZBGet cannot connect and its
queue stands still, which the watcher sees and NZBGet's log confirms (``stalled``). Or the
server answers and has no article to give, so that every download fails with none fetched: one
such failure is a dead upload, and so are several of one title, but another title's, with no
article got in between, is the account (``at_fault``).

While it is at fault the admin is told (``problems``), next to nothing is sent (``may_send``)
and no release is blamed. Each download that failed so is only set aside, on the blocklist, so
that the next try takes another. All of them are given back, and the first one's failure is no
longer counted, once an article gets through (``got_through``); what a search found and could
not send meanwhile is searched for again then too. If that never comes because
nothing is left to try, they are given back to be tried again (``try_again``). A release that
fails so again after it was given back, with the account well, is a dead upload.

What is known is kept in the database: a restart in the middle neither blames a release nor
sends more. Only the download watcher writes it.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta

from mediaman.domain.engine import state
from mediaman.domain.engine.decide.search_state import enqueue
from mediaman.domain.engine.decide.types import Unit
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

#: What is wrong meanwhile, and the problem ``health`` names for it.
CAUSE = "NZBGet gets nothing from its news server"
PROBLEM = (
    f"{CAUSE}, so nothing downloads. The account may have ended,"
    " or the server refuses its login: check it in NZBGet under Settings, News-Servers. Until a"
    " download gets through, mediaman only tries one now and then; it goes on by itself after that."
)
#: Why a download that failed meanwhile was set aside.
SET_ASIDE = "NZBGet got nothing from its news server"
#: How long after the last download sent one more is tried, and how long with one still there.
TRY_EVERY = timedelta(hours=1)
TRY_BESIDE = timedelta(days=1)
#: How long nothing may have been tried before what was set aside is tried again.
GIVE_BACK_AFTER = timedelta(hours=6)

#: How a search ends whose find the download client could not be sent (search.runner).
NOT_SENT = "client_busy"

#: The key in engine_meta: since when the account is at fault (None while it is not), and the
#: grabs that failed with no article fetched since one last was.
_KEY = "news_server"


def at_fault(conn: sqlite3.Connection, grab_id: int, *, now: str) -> bool:
    """Take note that the grab's download failed with not one article fetched, and tell whether
    the account is why."""
    grab = state.get_grab(conn, grab_id)
    if grab is None:
        return False
    down, dead = _read(conn)
    if down is None and _given_back(conn, grab):
        return False
    if grab_id not in dead:
        dead.append(grab_id)
    others = [state.get_grab(conn, other) for other in dead]
    if down is None and any(o is not None and _title(o) != _title(grab) for o in others):
        down = now
        logger.warning("NZBGet gets no article of any download from its news server")
    _write(conn, down, dead)
    return down is not None


def stalled(conn: sqlite3.Connection, *, now: str) -> None:
    """NZBGet cannot connect to its news server and its queue stands still."""
    down, dead = _read(conn)
    if down is None:
        logger.warning("NZBGet's queue stands still: its news server refuses it")
        _write(conn, now, dead)


def got_through(conn: sqlite3.Connection, *, now: str) -> None:
    """An article was downloaded, so the account is well."""
    down, dead = _read(conn)
    if down is None:
        if dead:
            _write(conn, None, [])
        return
    logger.info("NZBGet downloads from its news server again")
    unsent = conn.execute(
        "SELECT DISTINCT kind, title_id, season_number, reason FROM engine_search_jobs"
        " WHERE outcome = ? AND finished_at >= ?",
        (NOT_SENT, down),
    ).fetchall()
    _give_back(conn, None, dead, now)
    for job in unsent:
        unit = Unit(job["kind"], job["title_id"], job["season_number"])
        enqueue(conn, unit, job["reason"], now)


def try_again(conn: sqlite3.Connection, *, now: str) -> None:
    """Give back what was set aside once nothing has been tried for ``GIVE_BACK_AFTER``."""
    down, dead = _read(conn)
    if down is None or not dead:
        return
    last = parse_iso_utc(max((g["state_since"] for g in _failed(conn, dead)), default=None))
    at = parse_iso_utc(now)
    if last is None or at is None or at - last >= GIVE_BACK_AFTER:
        _give_back(conn, down, dead, now)


def may_send(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether a download may be sent now: always while the account is well, else one now and
    then to see whether it is again."""
    if _read(conn)[0] is None:
        return True
    last, under_way = conn.execute(
        "SELECT MAX(state_since), MAX(state IN ('queued', 'downloading')) FROM engine_grabs"
        " WHERE client_job_id IS NOT NULL"
    ).fetchone()
    at = parse_iso_utc(last)
    return at is None or now - at >= (TRY_BESIDE if under_way else TRY_EVERY)


def problems(conn: sqlite3.Connection) -> tuple[str, ...]:
    """The account's fault in plain words for the admin, as health reports."""
    return () if _read(conn)[0] is None else (PROBLEM,)


def _title(grab: sqlite3.Row) -> tuple[str, int]:
    return grab["kind"], grab["title_id"]


def _failed(conn: sqlite3.Connection, dead: Sequence[int]) -> list[sqlite3.Row]:
    """The grabs of *dead* recorded as failed: a crash may have come before that was."""
    grabs = [state.get_grab(conn, grab_id) for grab_id in dead]
    return [g for g in grabs if g is not None and g["state"] == "failed"]


def _given_back(conn: sqlite3.Connection, grab: sqlite3.Row) -> bool:
    """Whether the grab's release was set aside once before and given back."""
    return (
        conn.execute(
            "SELECT 1 FROM engine_grabs WHERE kind = ? AND title_id = ? AND release_title = ?"
            " AND state = 'failed' AND last_error = ? LIMIT 1",
            (*_title(grab), grab["release_title"], SET_ASIDE),
        ).fetchone()
        is not None
    )


def _give_back(conn: sqlite3.Connection, down: str | None, dead: Sequence[int], now: str) -> None:
    """Take the releases of the grabs *dead* off the blocklist, no longer count the failures
    that were counted, and have what they were for searched for again."""
    units: set[tuple[str, int, int]] = set()
    with state.own_transaction(conn):
        for grab in _failed(conn, dead):
            # A failure and its blocklist entries are written with one time.
            conn.execute(
                "DELETE FROM engine_blocklist WHERE kind = ? AND title_id = ?"
                " AND created_at = ? AND reason = ?",
                (*_title(grab), grab["state_since"], grab["last_error"]),
            )
            grab_units = state.grab_units(conn, grab["id"])
            units.update(grab_units)
            if not grab["our_fault"] and grab["origin"] != "upgrade":
                conn.executemany(
                    "UPDATE engine_wanted_attempts SET failures = MAX(failures - 1, 0),"
                    " gave_up_at = CASE WHEN failures > ? THEN gave_up_at END"
                    " WHERE kind = ? AND title_id = ? AND season_number = ?",
                    [(state.FAILURE_CAP, *unit) for unit in grab_units],
                )
            conn.execute(
                "UPDATE engine_grabs SET our_fault = 1, last_error = ? WHERE id = ?",
                (SET_ASIDE, grab["id"]),
            )
        _put(conn, down, [])
    for kind, title_id, season in sorted(units):
        unit = Unit(kind, title_id, None if kind == "movie" else season)  # type: ignore[arg-type]
        enqueue(conn, unit, "retry", now)


def _read(conn: sqlite3.Connection) -> tuple[str | None, list[int]]:
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (_KEY,)).fetchone()
    if row is None:
        return None, []
    kept = json.loads(row[0])
    return kept["down"], kept["dead"]


def _write(conn: sqlite3.Connection, down: str | None, dead: list[int]) -> None:
    with state.own_transaction(conn):
        _put(conn, down, dead)


def _put(conn: sqlite3.Connection, down: str | None, dead: list[int]) -> None:
    if down is None and not dead:
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (_KEY,))
        return
    conn.execute(
        "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (_KEY, json.dumps({"down": down, "dead": dead})),
    )
