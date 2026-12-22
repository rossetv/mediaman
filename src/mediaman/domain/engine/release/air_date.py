"""The day a release name says its episode aired, as news and talk shows are posted.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr), Copyright (c) Team Sonarr, GPL-3.0: the
daily-series regexes of ``Parser/Parser.cs``, a date followed by another number being no single
day, and a day and a month that could be either way round being refused. Deliberate difference:
a year first is never read with its day before its month.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from mediaman.domain.engine.release.language import reads_as_title_word

_YEAR, _MONTH, _DAY = r"(?:19[5-9]\d|20\d\d)", r"(?:0[1-9]|1[0-2])", r"(?:0[1-9]|[12]\d|3[01])"
# 2026.12.01, 20261201, and 25.12.2026 or 12.25.2026.
_DATE = (
    rf"(?<!\d)(?:{_YEAR}(?P<sep>[-_. ]){_MONTH}(?P=sep){_DAY}|{_YEAR}{_MONTH}{_DAY}"
    rf"|{_DAY}(?P<sep2>[-_. ]){_DAY}(?P=sep2){_YEAR})(?!\d)"
)
#: One that no more of a date or a time follows at once.
AIR_DATE = _DATE + r"(?![-_. ]\d\d[-_. ]\d\d(?!\d))"
_MONTHS = re.compile(
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?",
    re.I,
)
#: What makes a date the first of a few days: "-05", " to 05", ".05", unless the number starts a
#: title, as the word after it, the last group, then says.
_GOES_ON = re.compile(
    r"-\d{1,2}(?![a-z\d])|[-_. ]+(?:to|thru|through|and|&|\+)[-_. ]+\d{1,2}(?![a-z\d])"
    r"|[-_. ]+(?P<number>[0-3]\d|(?:19|20)\d\d)(?![a-z\d])(?:[_. ]+(?P<word>[a-z]+)(?![a-z\d]))?",
    re.I,
)
_ANY_DATE = re.compile(_DATE)


def holds_a_date(name: str) -> bool:
    return _ANY_DATE.search(name) is not None


def is_a_range(day: date, after: str) -> bool:
    """Whether *after*, what follows *day* in a name, may make it one of several days."""
    more = _GOES_ON.match(after)
    if more is None:
        return holds_a_date(after)
    number, word = more["number"] or "0", more["word"] or ""
    a_day = number[0] == "0" or int(number) == (day + timedelta(days=1)).day
    in_a_title = reads_as_title_word(word.lower()) and not _MONTHS.fullmatch(word)
    return a_day or not in_a_title or holds_a_date(after)


def read_air_date(text: str) -> date | None:
    """The day *text*, which matched ``AIR_DATE``, says; None for one that is no day, or that
    could be two."""
    if text.isdigit():
        year, month, day = int(text[:4]), int(text[4:6]), int(text[6:])
    else:
        first, second, third = map(int, re.findall(r"\d+", text))
        if first > 31:
            year, month, day = first, second, third
        elif first <= 12 and second <= 12 and first != second:
            return None
        else:
            year, month, day = third, min(first, second), max(first, second)
    try:
        return date(year, month, day)
    except ValueError:
        return None
