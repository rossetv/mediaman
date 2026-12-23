"""Whether NZBGet's news server account is at fault rather than what is downloaded.

An account that has lapsed or is refused shows in two ways. Either NZBGet cannot connect and its
queue stands still, which the watcher sees and NZBGet's log confirms (``stalled``). Or every
download fails with not one article fetched (``at_fault``). One such failure is a dead upload.
Several soon after one another, with no article got in between, are the account when they are of
different titles, or when NZBGet's log says that a server failed; else each is a dead upload.

While it is at fault the admin is told (``problems``), next to nothing is sent (``may_send``)
and no release is blamed. Each download that failed so is only set aside, on the blocklist, so
that the next try takes another. All of them are given back, the failures counted before it was
known are no longer counted, and what a search found and could not send is searched for again,
once an article gets through (``got_through``). If that never comes because nothing is left to
try, they are given back to be tried again (``try_again``). Only an article that got through
proves the account well: a log that names no failing server does not, as a server that refuses
every article need not show in it. So a release is a dead upload when it fails so once more after
it was given back and an article has got through since.

What is known is kept in the database: a restart in the middle neither blames a release nor
sends more. The download watcher writes it, and an admin's check of NZBGet (``look_again``).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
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
#: How soon after one another downloads must fail so to have one cause.
TOGETHER = timedelta(hours=6)
#: How long nothing may have been tried before what was set aside is tried again.
GIVE_BACK_AFTER = timedelta(hours=6)

#: How a search ends whose find the download client could not be sent (search.runner).
NOT_SENT = "client_busy"

#: The key in engine_meta: since when the account is at fault (None while it is not), and the
#: grabs that failed with no article fetched since one last was.
_KEY = "news_server"
#: The key in engine_meta: when an article was last noted to have got through.
_GOT = "news_server_got"
#: The key in engine_meta: there once a fault was forgotten on an admin's word, until an article
#: gets through.
_UNPROVEN = "news_server_unproven"
#: What is told of it meanwhile.
NOT_PROVEN = "The next download will show whether NZBGet’s news server works."


def at_fault(
    conn: sqlite3.Connection,
    grab_id: int,
    *,
    now: str,
    server_fails: Callable[[str], bool | None],
) -> bool:
    """Take note that the grab's download failed with not one article fetched, and tell whether
    the account is why. *server_fails* says whether NZBGet's log has a server failing since a
    time, None when that cannot be told; it is asked only where that decides."""
    grab = state.get_grab(conn, grab_id)
    if grab is None:
        return False
    down, dead = _read(conn)
    if down is None and grab_id not in dead and _had_its_chance(conn, grab):
        return False
    if down is None and not _lately(conn, dead, now, TOGETHER):
        dead = []
    if grab_id not in dead:
        dead.append(grab_id)
    if down is None and len(dead) > 1:
        run = [g for g in (state.get_grab(conn, other) for other in dead) if g is not None]
        if any(_title(g) != _title(grab) for g in run) or server_fails(run[0]["created_at"]):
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
    _note_got(conn, now)
    if unproven(conn):
        with state.own_transaction(conn):
            conn.execute("DELETE FROM engine_meta WHERE key = ?", (_UNPROVEN,))
    down, dead = _read(conn)
    if down is None:
        if dead:
            _write(conn, None, [])
        return
    logger.info("NZBGet downloads from its news server again")
    _send_again(conn, dead, now)


def look_again(conn: sqlite3.Connection, *, now: str) -> None:
    """An admin has had NZBGet checked: forget the fault and try again what it held up. No
    article got through, so should the server still give nothing, the downloads tell so anew."""
    down, dead = _read(conn)
    if down is not None:
        _send_again(conn, dead, now)
        with state.own_transaction(conn):
            conn.execute(
                "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (_UNPROVEN, now)
            )


def unproven(conn: sqlite3.Connection) -> bool:
    """Whether a fault was forgotten and nothing has shown since that the account works."""
    return (
        conn.execute("SELECT 1 FROM engine_meta WHERE key = ?", (_UNPROVEN,)).fetchone() is not None
    )


def unsent(conn: sqlite3.Connection) -> list[tuple[Unit, str]]:
    """What a search found last and could not send, each with why it was searched for."""
    jobs = conn.execute(
        "SELECT kind, title_id, season_number, reason FROM engine_search_jobs"
        " WHERE outcome = ? AND id IN (SELECT MAX(id) FROM engine_search_jobs"
        # A copy a person chose, kept beside the searches, is none.
        " WHERE reason != 'chosen' GROUP BY kind, title_id, season_number)",
        (NOT_SENT,),
    ).fetchall()
    return [(Unit(j["kind"], j["title_id"], j["season_number"]), j["reason"]) for j in jobs]


def _send_again(conn: sqlite3.Connection, dead: Sequence[int], now: str) -> None:
    jobs = unsent(conn)
    _give_back(conn, None, dead, now)
    for unit, reason in jobs:
        enqueue(conn, unit, reason, now)


def try_again(conn: sqlite3.Connection, *, now: str) -> None:
    """Give back what was set aside once nothing has been tried for ``GIVE_BACK_AFTER``."""
    down, dead = _read(conn)
    if down is not None and dead and not _lately(conn, dead, now, GIVE_BACK_AFTER):
        _give_back(conn, down, dead, now)


def may_send(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether a download may be sent now: always while the account is well, else one now and
    then to see whether it is again."""
    if _read(conn)[0] is None:
        return True
    # A time still to come was written before the clock was set back.
    last, under_way = conn.execute(
        "SELECT MAX(state_since), MAX(state IN ('queued', 'downloading')) FROM engine_grabs"
        " WHERE client_job_id IS NOT NULL AND state_since <= ?",
        (now.isoformat(),),
    ).fetchone()
    at = parse_iso_utc(last)
    return at is None or now - at >= (TRY_BESIDE if under_way else TRY_EVERY)


def problems(conn: sqlite3.Connection) -> tuple[str, ...]:
    """The account's fault in plain words for the admin, as health reports."""
    return () if _read(conn)[0] is None else (PROBLEM,)


def _lately(conn: sqlite3.Connection, dead: Sequence[int], now: str, within: timedelta) -> bool:
    """Whether the last of the grabs *dead* failed less than *within* ago (or ahead, by a clock
    set back since)."""
    last = parse_iso_utc(max((g["state_since"] for g in _failed(conn, dead)), default=None))
    at = parse_iso_utc(now)
    return last is not None and at is not None and abs(at - last) < within


def _title(grab: sqlite3.Row) -> tuple[str, int]:
    return grab["kind"], grab["title_id"]


def _failed(conn: sqlite3.Connection, dead: Sequence[int]) -> list[sqlite3.Row]:
    """The grabs of *dead* recorded as failed: a crash may have come before that was."""
    grabs = [state.get_grab(conn, grab_id) for grab_id in dead]
    return [g for g in grabs if g is not None and g["state"] == "failed"]


def _had_its_chance(conn: sqlite3.Connection, grab: sqlite3.Row) -> bool:
    """Whether the grab's release was set aside while the account was at fault, and an article
    has got through since: the account was well for this try."""
    return (
        conn.execute(
            "SELECT 1 FROM engine_grabs WHERE kind = ? AND title_id = ? AND release_title = ?"
            " AND state = 'failed' AND last_error = ?"
            " AND state_since <= (SELECT value FROM engine_meta WHERE key = ?) LIMIT 1",
            (*_title(grab), grab["release_title"], SET_ASIDE, _GOT),
        ).fetchone()
        is not None
    )


def _note_got(conn: sqlite3.Connection, now: str) -> None:
    """Keep that an article got through, where a release set aside since the last one noted
    waits to hear of it: the watcher says so at every look while something downloads."""
    waits = conn.execute(
        "SELECT 1 FROM engine_grabs WHERE state = 'failed' AND last_error = ? AND state_since >"
        " COALESCE((SELECT value FROM engine_meta WHERE key = ?), '') LIMIT 1",
        (SET_ASIDE, _GOT),
    ).fetchone()
    if waits is None:
        return
    with state.own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (_GOT, now),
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
