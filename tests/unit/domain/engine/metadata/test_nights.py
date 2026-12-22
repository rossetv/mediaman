"""Whole calendars of made-up shows, as TMDB and TVmaze list them: a release named by the night an
episode aired is that episode's, for every night, whichever source leaves one out or numbers them
otherwise."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

import pytest

from mediaman.domain.engine.decide.dated import aired_then
from mediaman.domain.engine.decide.whose import Told
from mediaman.domain.engine.metadata.numbering import plan_refresh
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.release.parse_tv import parse_series

DAY = timedelta(days=1)
START = date(2023, 9, 4)  # a Monday
WEEKS = 120
#: Weeks with no show, by their place in the calendar: a fortnight at new year, three weeks in summer.
BREAKS = frozenset({15, 16, 47, 48, 49, 68, 69, 100, 101, 102})


def _calendar(weekdays: Collection[int]) -> list[date]:
    days = (START + n * DAY for n in range(WEEKS * 7))
    return [d for d in days if d.weekday() in weekdays and (d - START).days // 7 not in BREAKS]


WEEKNIGHTS = _calendar(range(5))
#: A night in the middle of a week, one on a Friday, and the last before a break.
MIDWEEK, FRIDAY, BEFORE_BREAK = date(2024, 11, 13), date(2024, 11, 15), date(2024, 12, 20)


@dataclass(frozen=True)
class Calendar:
    nights: list[date]
    #: Whether the show of that night starts after midnight.
    late: Callable[[date], bool]
    #: Whether TMDB gives such a one the day after.
    day_after: bool = True


def _always(_night: date) -> bool:
    return True


def _never(_night: date) -> bool:
    return False


CALENDARS = {
    "23:35": Calendar(WEEKNIGHTS, _never),
    # Five in the small hours, after a match that ran over.
    "23:35, a few after midnight": Calendar(WEEKNIGHTS, set(WEEKNIGHTS[40::110]).__contains__),
    "23:35, a few after midnight dated by the night": Calendar(
        WEEKNIGHTS, set(WEEKNIGHTS[40::110]).__contains__, day_after=False
    ),
    "00:35": Calendar(WEEKNIGHTS, _always),
    "00:35 dated by the night": Calendar(WEEKNIGHTS, _always, day_after=False),
    "00:35 on four nights": Calendar(_calendar(range(4)), _always),
    "00:35 once a week": Calendar(_calendar([5]), _always),
    "00:35, then 23:35 from a midweek night": Calendar(WEEKNIGHTS, lambda d: d < MIDWEEK),
    "00:35, then 23:35 after a weekend": Calendar(WEEKNIGHTS, lambda d: d <= FRIDAY),
    "00:35, then 23:35 after a break": Calendar(WEEKNIGHTS, lambda d: d <= BEFORE_BREAK),
    "00:35, then 23:35 for the last three nights": Calendar(
        WEEKNIGHTS, lambda d: d < WEEKNIGHTS[-3]
    ),
    "23:35, then 00:35 from a midweek night": Calendar(WEEKNIGHTS, lambda d: d >= MIDWEEK),
}


def _listed(entries: Iterable[tuple[int, EpisodeInfo]]) -> tuple[SeasonInfo, ...]:
    """The episodes numbered in order within the season each is of."""
    seasons: dict[int, list[EpisodeInfo]] = {}
    for season, ep in entries:
        held = seasons.setdefault(season, [])
        numbered = {"season_number": season, "episode_number": len(held) + 1}
        fields = {k: getattr(ep, k) for k in ("title", "air_date_utc", "aired_on")}
        held.append(
            EpisodeInfo(
                **numbered, **fields, tmdb_episode_id=ep.tmdb_episode_id,
                after_midnight=ep.after_midnight,
            )
        )  # fmt: skip
    return tuple(SeasonInfo(n, tuple(eps)) for n, eps in sorted(seasons.items()))


def _tmdb(cal: Calendar, nights: Iterable[date], title: Callable[[date], str | None]):
    """Seasons counted from the start, one a year from September."""
    return SeriesInfo(1, "Made Up Tonight", seasons=_listed(
        (
            (night - START).days // 365 + 5,
            EpisodeInfo(
                1, 1, title=title(night), tmdb_episode_id=(night - START).days + 1,
                air_date_utc=str(night + DAY if cal.late(night) and cal.day_after else night),
            ),
        )
        for night in sorted(nights)
    ))  # fmt: skip


def _tvmaze(cal: Calendar, nights: Iterable[date], title: Callable[[date], str | None]):
    """Seasons by the year of the night."""
    return _listed(
        (
            night.year,
            EpisodeInfo(
                1, 1, title=title(night), aired_on=str(night), after_midnight=cal.late(night),
                air_date_utc=f"{night + DAY}T0{5 if cal.late(night) else 4}:35:00+00:00",
            ),
        )
        for night in sorted(nights)
    )  # fmt: skip


def _unsure(cal: Calendar, ours: Iterable[date], theirs: Iterable[date], *, titled: bool) -> int:
    """How many nights are left unsure; that every other is matched to its own is checked."""

    def title(night: date) -> str | None:
        return f"Guest {night:%j of %Y}" if titled else None

    ours = sorted(ours)
    plan = plan_refresh(_tmdb(cal, ours, title), "tmdb", tvmaze=_tvmaze(cal, theirs, title))
    items = {(i["season_number"], i["episode_number"]): i for i in plan.episodes}
    told = {
        place: Told(None, i["aired_on"] or i["air_date_utc"], sure=i["aired_on"] is not None)
        for place, i in items.items()
    }
    night_of = {place: START + (i["tmdb_episode_id"] - 1) * DAY for place, i in items.items()}
    unsure = {night_of[place] for place, t in told.items() if not t.sure}
    sure = {*ours} - unsure
    wrong = {}
    for night in sorted({*ours, *cal.nights}):
        around = {p: t for p, t in told.items() if abs((night_of[p] - night).days) < 9}
        post = parse_series(f"Made.Up.Tonight.{night:%Y.%m.%d}.1080p.WEB.h264-GRP")
        found = [night_of[p] for p in aired_then(post, around, by_date=True, daily=True)]
        # Beside one that is unsure a post may be left, but is never taken for another night's.
        if found != ([night] if night in sure else []) and not (len(found) > 1 and unsure):
            wrong[night] = found
    assert wrong == {}
    return len(unsure)


#: A night each source leaves out, and a Sunday each has alone.
GONE_HERE, GONE_THERE = date(2024, 3, 6), date(2024, 4, 18)
MORE_HERE, MORE_THERE = date(2024, 5, 12), date(2024, 6, 2)


@pytest.mark.parametrize("titled", [True, False], ids=["with titles", "without titles"])
@pytest.mark.parametrize("name", CALENDARS)
def test_every_night_is_matched_to_its_own_dated_post(name, titled):
    cal = CALENDARS[name]
    ours = {*cal.nights, MORE_HERE} - {GONE_HERE}
    theirs = {*cal.nights, MORE_THERE} - {GONE_THERE}

    assert _unsure(cal, ours, theirs, titled=titled) == 0


def test_a_show_every_night_of_the_week_is_told_by_its_titles_alone():
    cal = Calendar(_calendar(range(7)), _always)
    ours, theirs = {*cal.nights} - {GONE_HERE}, {*cal.nights} - {GONE_THERE}
    assert _unsure(cal, ours, theirs, titled=True) == 0


def test_nights_tvmaze_lists_nothing_near_are_unsure_for_a_late_show_alone():
    """TVmaze begins ten months in, and lacks a summer; the show is on at 00:35 throughout."""
    hole = (date(2025, 3, 3), date(2025, 6, 2))
    listed = [d for d in WEEKNIGHTS if d >= date(2024, 7, 1) and not hole[0] <= d < hole[1]]
    far = sum(min(abs(d - n) for n in listed) > 14 * DAY for d in WEEKNIGHTS)
    assert far > 200
    assert _unsure(Calendar(WEEKNIGHTS, _always), WEEKNIGHTS, listed, titled=False) in (
        far,
        far + 1,
    )
    assert _unsure(Calendar(WEEKNIGHTS, _never), WEEKNIGHTS, listed, titled=False) == 0


@pytest.mark.parametrize("day_after", [True, False])
@pytest.mark.parametrize("size", [1, 2, 3, 5, 10])
def test_a_few_nights_tvmaze_lists_in_a_long_gap_date_none_a_day_off(day_after, size):
    """Those at the edges are missing in TMDB, which could as well have them a day off."""
    cal = Calendar(WEEKNIGHTS, _always, day_after)
    starts = range(20, len(WEEKNIGHTS) - size, 61)
    listed = [night for at in starts for night in WEEKNIGHTS[at : at + size]]
    for gone in ({WEEKNIGHTS[at] for at in starts}, {WEEKNIGHTS[at + size - 1] for at in starts}):
        assert _unsure(cal, set(WEEKNIGHTS) - gone, listed, titled=False) > 200
