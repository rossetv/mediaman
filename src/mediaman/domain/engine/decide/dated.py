"""Which episode a release or a file is of that is named by the day it aired.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Copyright (c) Team Sonarr, GPL-3.0: of
``Tv/EpisodeService.cs``, an episode found by its air date, and a part's number counting the
episodes of one day. Deliberate differences: a title tells more than the day, which sources give a
day apart for a show after midnight, a day off is allowed for a time zone, and a special is taken
by its title alone.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from itertools import pairwise, takewhile

from mediaman.domain.engine.decide.whose import (
    _GROUP_ONLY,
    _PART,
    Place,
    Told,
    _by_title,
    _day,
    _tag,
    _title_keys,
    _words,
)
from mediaman.domain.engine.release.parse_tv import ParsedSeries

#: "Part 2", "Pt.2"; not Portuguese audio.
_PART_NUMBER = re.compile(
    r"(?<![a-z0-9])(?:part|pt)[-_. ]?(\d{1,2})(?!\.\d(?!\d))(?![a-z\d])", re.I
)
_PARTS_ON = re.compile(r"[-_. ]*(?:[-&+]|and|to)[-_. ]*\d{1,2}(?![\da-z])", re.I)
#: What is shown beside a race or a match and posted under its day.
_BESIDE_IT = re.compile(
    r"(?<![a-z])(?:qualifying|qualification|practice|fp[-_. ]?[1-3]|sprint|shakedown|podium"
    r"|warm[-_. ]?up|prelims?|preliminaries"
    r"|(?:pre|post|after)[-_. ]?(?:race|show|game|match|fight)|weigh[-_. ]?ins?|countdown"
    r"|kick[-_. ]?off|press[-_. ]conference|highlights?|recap|preview|web[-_. ]?(?:extra|exclusive)"
    r"|extended[-_. ]interview|behind[-_. ]the[-_. ]scenes)(?![a-z])",
    re.I,
)


def aired_then(
    parsed: ParsedSeries, told: Mapping[Place, Told], *, by_date: bool, daily: bool
) -> tuple[Place, ...]:
    """The episodes of *told* that *parsed*, named by a day, may be: one where that is settled,
    several of one day that nothing tells apart, none where no episode is known to fit. *by_date*
    says the show's releases are mostly named so, and *daily* that it is news, a talk show or on
    most days of the week."""
    day = parsed.air_date
    if day is None:
        return ()
    days = {place: aired for place, t in told.items() if (aired := _day(t.aired))}
    near = sorted(place for place, aired in days.items() if abs((aired - day).days) <= 1)
    number, words = _part_said(parsed.after)
    titles = {place: told[place].title or "" for place in near}
    said = _by_title(_words(words), [_title_keys(titles[place]) for place in near])[0]
    named = {near[at] for at in said}
    found = [place for place in near if days[place] == day and told[place].sure]
    if named and not named & set(found) and not has_words(words, [titles[p] for p in found]):
        found = sorted(named)
    elif found:
        # One that may have aired that day as well.
        found = [place for place in near if days[place] == day]
        found = [place for place in found if place in named] or found
    elif not by_date and not _says_more(words) and _may_be_a_day_off(near, days):
        found = near
    if number is not None:
        found = _of_part(number, found, titles)
    if len(found) == 1 and not found[0][0] and found[0] not in named:
        return ()
    beside = [] if daily else [_run_on(what) for what in _BESIDE_IT.findall(words)]
    return tuple(p for p in found if all(what in _run_on(titles[p]) for what in beside))


def has_words(after: str, titles: Sequence[str]) -> bool:
    """Whether the words before the tags in *after* stand together in one of *titles*, as one of
    two guests may in the title of a night with both."""
    said = _said(after)
    for title in titles:
        own = [folded for _, folded in _words(title)]
        if any(own[at : at + len(said)] == said for at in range(len(own))):
            return True
    return False


def _said(after: str) -> list[str]:
    return [word[1] for word in takewhile(lambda word: not _tag(word), _words(after))]


def says_the_same(one: ParsedSeries, other: ParsedSeries) -> bool:
    """Whether two names give one day, and the same words before their tags."""
    return (
        one.air_date is not None
        and one.air_date == other.air_date
        and _said(one.after) == _said(other.after)
    )


def _run_on(text: str) -> str:
    return re.sub(r"[-_. ]", "", text).lower()


def gives_only_a_day(parsed: ParsedSeries) -> bool:
    """Whether a name says nothing of which episode it is but the day it aired."""
    number, words = _part_said(parsed.after)
    return parsed.air_date is not None and number is None and not _says_more(words)


def _says_more(after: str) -> bool:
    """Whether words nobody knows stand before the tags in *after*."""
    words = [] if _GROUP_ONLY.fullmatch(after) else _words(after)
    return bool(words) and not _tag(words[0])


def _may_be_a_day_off(near: Collection[Place], days: Mapping[Place, date]) -> bool:
    """Whether the one episode *near* the day may be meant by it, as in another time zone. Not of
    a show that ever aired two days in a row or twice in that week, nor of one with a single day
    listed: its episode of the very day may only not be listed yet."""
    aired = sorted({day for (season, _), day in days.items() if season})
    if len(near) != 1 or len(aired) < 2:
        return False
    [only] = near
    return all((later - day).days > 1 for day, later in pairwise(aired)) and all(
        place == only or abs((day - days[only]).days) >= 7 for place, day in days.items()
    )


def _part_said(after: str) -> tuple[int | None, str]:
    """The number of the part *after*, what follows the date in a name, says it is, None for none
    and 0 for several, and the name without it."""
    parts = list(_PART_NUMBER.finditer(after))
    if not parts:
        return None, after
    start, end = parts[0].span()
    alone = len(parts) == 1 and not _PARTS_ON.match(after, end)
    return int(parts[0][1]) if alone else 0, after[:start] + after[end:]


def _of_part(number: int, found: Sequence[Place], titles: Mapping[Place, str]) -> list[Place]:
    """Those of *found* that are part *number*: by what their titles number, else in the order of
    the day. One episode whose title numbers no part is the whole, not a part."""
    own = {place: part[0] for place in found if (part := _PART.search(titles[place]))}
    if own:
        # A part in words or numerals is not compared.
        numbers = {place: re.search(r"\d+", part) for place, part in own.items()}
        if not all(numbers.values()):
            return []
        return [place for place, n in numbers.items() if n and int(n[0]) == number]
    one_season = len({season for season, _ in found}) == 1
    return [found[number - 1]] if one_season and 1 <= number <= len(found) > 1 else []
