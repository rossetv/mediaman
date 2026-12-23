"""Whether a show's releases are named by the day an episode aired, as news and talk shows are."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, timedelta

from mediaman.domain.engine.metadata.refresh import airs_by_date
from mediaman.domain.engine.release.air_date import holds_a_date
from mediaman.domain.engine.release.parse_tv import holds_a_written_date, parse_series

#: The days that eight on four days of each week span at most.
_TWO_WEEKS = timedelta(days=11)


def airs_daily(
    conn: sqlite3.Connection, series: sqlite3.Row, episodes: Iterable[sqlite3.Row]
) -> bool:
    """Whether it is news or a talk show, or aired on four days or more of a week for two weeks."""
    if series["series_type"] == "anime":
        return False
    if airs_by_date(conn, series["id"]):
        return True
    days = sorted({day for e in episodes if e["season_number"] and (day := aired_day(e))})
    return any(last - first <= _TWO_WEEKS for first, last in zip(days, days[7:], strict=False))


def posted_by_date(conn: sqlite3.Connection, series: sqlite3.Row, *, daily: bool) -> bool:
    """Whether it is one: it *airs daily*, or a file of it came from such a release. It is then
    searched for by date too, which costs queries, and an episode is not taken for that of the day
    before or after."""
    if daily or series["series_type"] == "anime":
        return daily
    files = conn.execute(
        "SELECT release_title FROM engine_episode_files"
        " WHERE series_id = ? AND release_title IS NOT NULL",
        (series["id"],),
    )
    return any(
        (holds_a_date(name) or holds_a_written_date(name)) and parse_series(name).air_date
        for (name,) in files
    )


def aired_day(episode: sqlite3.Row) -> date | None:
    """The day it aired, or one that may be a day off it where ``aired_on`` does not say."""
    try:
        return date.fromisoformat((episode["aired_on"] or episode["air_date_utc"] or "")[:10])
    except ValueError:
        return None


def asked_days(episode: sqlite3.Row) -> tuple[date, ...]:
    """The days it is searched for by: the one it aired, or where that is unsure, that day and the
    night before, which a time in UTC and a date after midnight are both a day after."""
    day = aired_day(episode)
    if day is None:
        return ()
    return (day,) if episode["aired_on"] else (day - timedelta(days=1), day)
