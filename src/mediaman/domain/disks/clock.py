"""The count of how long a disk has been missing, and what that count allows."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import NamedTuple

_ASK_AFTER = timedelta(hours=1)
_GONE_AFTER = timedelta(days=7)
_KEEP_SECOND_COPY = timedelta(days=1)
# A longer gap between two looks means mediaman was not running.
_LONGEST_GAP = timedelta(minutes=5)


class Absence(NamedTuple):
    away_since: datetime | None = None
    away_seconds: int = 0
    looked_at: datetime | None = None
    asked_at: datetime | None = None
    answer: str | None = None
    back_at: datetime | None = None


def step(absence: Absence, *, missing: bool, counts: bool, now: datetime) -> Absence:
    """Return *absence* after a look at the disk; *counts* says the time since the last one may count."""
    # Whole seconds, so that the gaps add up to no more than the time that passed.
    now = now.replace(microsecond=0)
    if not missing:
        return absence if absence.away_since is None else Absence(back_at=now)
    if absence.away_since is None or absence.looked_at is None:
        return Absence(away_since=now, looked_at=now)
    gap = now - absence.looked_at
    counted = int(gap.total_seconds()) if counts and timedelta(0) < gap < _LONGEST_GAP else 0
    return absence._replace(away_seconds=absence.away_seconds + counted, looked_at=now)


def asks(absence: Absence) -> bool:
    """Say whether an admin is to be asked if the disk is coming back."""
    return absence.answer != "coming" and absence.away_seconds >= _ASK_AFTER.total_seconds()


def is_gone(absence: Absence) -> bool:
    """Say whether a week has been counted and nobody answered."""
    return absence.answer is None and absence.away_seconds >= _GONE_AFTER.total_seconds()


def counts_on(absence: Absence, now: datetime) -> datetime:
    """Return the earliest time the disk can count as gone."""
    return now + max(_GONE_AFTER - timedelta(seconds=absence.away_seconds), timedelta(0))


def may_drop_second_copy(back_at: datetime | None, now: datetime) -> bool:
    """Say whether a returned disk has been there long enough to delete a second copy."""
    return back_at is not None and now - back_at >= _KEEP_SECOND_COPY
