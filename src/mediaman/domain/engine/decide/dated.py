"""Which episode a release or a file is of that is named by the day it aired.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Copyright (c) Team Sonarr, GPL-3.0: of
``Tv/EpisodeService.cs``, an episode found by its air date, and a part's number counting the
episodes of one day. Deliberate differences: a day off is allowed for a time zone, a title tells
episodes of one day apart too, and a special counts as any other episode.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from mediaman.domain.engine.decide.whose import (
    _PART,
    Place,
    Told,
    _by_title,
    _day,
    _title_keys,
    _words,
)
from mediaman.domain.engine.release.parse_tv import ParsedSeries

#: "Part 2", "Pt.2"; not Portuguese audio.
_PART_NUMBER = re.compile(
    r"(?<![a-z0-9])(?:part|pt)[-_. ]?(\d{1,2})(?!\.\d(?!\d))(?![a-z\d])", re.I
)
_PARTS_ON = re.compile(r"[-_. ]*(?:[-&+]|and|to)[-_. ]*\d{1,2}(?![\da-z])", re.I)


def aired_then(parsed: ParsedSeries, told: Mapping[Place, Told]) -> tuple[Place, ...]:
    """The episodes of *told* that *parsed*, named by a day, may be: one where that is settled,
    several of one day that nothing tells apart, none where no episode is known to fit.

    A day off counts only for a show with no other episode within the week: of a nightly one, the
    episode of the named day may only not be listed yet. A time in UTC may be the next day's or
    the day's before, so it is never taken for the very day."""
    day = parsed.air_date
    if day is None:
        return ()
    days = {place: aired for place, t in told.items() if (aired := _day(t.aired))}
    near = sorted(place for place, aired in days.items() if abs((aired - day).days) <= 1)
    timed = {place for place in near if len((told[place].aired or "").strip()) > len("YYYY-MM-DD")}
    if any(days[place] == day and place not in timed for place in near):
        found = [place for place in near if days[place] == day or place in timed]
        return (found[0],) if len(found) == 1 else _told_apart(parsed.after, found, told)
    if len(near) == 1:
        [only] = near
        if all(p == only or abs((d - days[only]).days) >= 7 for p, d in days.items()):
            return (only,)
    return ()


def _told_apart(
    after: str, found: Sequence[Place], told: Mapping[Place, Told]
) -> tuple[Place, ...]:
    """The one of *found*, episodes of one day, that *after*, what follows the date in the name,
    says by its title or its part; all of them where it says none, or two."""
    titles = [told[place].title or "" for place in found]
    parts = list(_PART_NUMBER.finditer(after))
    by_part: set[int] | None = None
    if parts:
        start, end = parts[0].span()
        alone = len(parts) == 1 and not _PARTS_ON.match(after, end)
        by_part = _of_part(int(parts[0][1]), titles, found) if alone else set()
        after = after[:start] + after[end:]
    picked = _by_title(_words(after), [_title_keys(title) for title in titles])[0]
    if by_part is not None:
        picked = picked & by_part if picked else by_part
    return (found[picked.pop()],) if len(picked) == 1 else tuple(found)


def _of_part(number: int, titles: Sequence[str], found: Sequence[Place]) -> set[int]:
    """Which of *found* is part *number*: by what their *titles* number, else in order."""
    own = [part[0] if (part := _PART.search(title)) else "" for title in titles]
    if any(own):
        numbers = [re.search(r"\d+", part) for part in own]
        # A part in words or numerals is not compared.
        if any(part and not n for part, n in zip(own, numbers, strict=True)):
            return set()
        return {i for i, n in enumerate(numbers) if n and int(n[0]) == number}
    one_season = len({season for season, _ in found}) == 1
    return {number - 1} if one_season and 1 <= number <= len(found) else set()
