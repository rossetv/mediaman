"""Jinja2 environment, size fitting, and the subject and preheader of one person's weekly mail."""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from mediaman.services.mail.sending import one_line

from ._types import Arrived, Trending, UpNext, Week

if TYPE_CHECKING:
    from jinja2 import Template

logger = logging.getLogger(__name__)

# Lazy Jinja2 environment — built once on the first call to send_newsletter,
# not at module import time.  This avoids touching the filesystem during
# import (beneficial for tests and CLI subcommands that never send mail) while
# still sharing the compiled environment across all subsequent calls.
_TEMPLATE_DIR = Path(__file__).parent / "templates"

try:
    from jinja2 import Environment, FileSystemLoader
    from jinja2 import TemplateError as _TemplateError
except ImportError:  # pragma: no cover
    Environment = None  # type: ignore[assignment,misc]
    FileSystemLoader = None  # type: ignore[assignment,misc]
    _TemplateError = Exception  # type: ignore[assignment,misc]

# Shared environment rebuilt only once per process lifetime.
# The lock prevents a data race when the scheduler and FastAPI thread-pool
# both call send_newsletter concurrently and each see _JINJA_ENV is None.
_JINJA_ENV: Environment | None = None
_JINJA_ENV_LOCK = threading.Lock()


def _get_jinja_env() -> Environment | None:
    """Return the shared Jinja2 environment, built on first call, or None when Jinja2 or
    the template directory is unavailable so callers can degrade.
    """
    global _JINJA_ENV
    # Fast path — no lock needed for the read once the env is built.
    if _JINJA_ENV is not None:
        return _JINJA_ENV
    with _JINJA_ENV_LOCK:
        # Re-check inside the lock to avoid double-init if two threads
        # raced past the fast-path check above.
        if _JINJA_ENV is not None:
            return _JINJA_ENV
        if Environment is None:  # pragma: no cover
            return None
        try:
            _JINJA_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATE_DIR)), autoescape=True)
        except (FileNotFoundError, _TemplateError):  # pragma: no cover
            logger.exception("Jinja2 environment could not be initialised")
            return None
    return _JINJA_ENV


# Gmail cuts a mail at 102 KB, and the unsubscribe link is at its end.
_MAX_BYTES = 102_000
# What a provider that tracks clicks (Mailgun, SES) adds to each link.
_TRACKING_BYTES = 300

_MAX_TITLE = 200
_MAX_REASON = 320

_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

# How much of each section the mail draws, and what it gives up, in turn, to stay under the
# cut: (shows up next, picks in full, posters of what they asked for, library posters,
# trending posters).
_FITS = (
    (5, 6, 8, 8, 8),
    (5, 6, 8, 8, 0),
    (5, 6, 8, 4, 0),
    (5, 6, 4, 4, 0),
    (5, 3, 4, 4, 0),
    (5, 3, 4, 0, 0),
    (1, 3, 4, 0, 0),
    (1, 0, 4, 0, 0),
)

_Titled = TypeVar("_Titled", UpNext, Arrived, Trending)


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


def _number(n: int) -> str:
    return _NUMBERS[n] if 0 <= n < len(_NUMBERS) else str(n)


def _date(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]}"


def _day(d: date, sent_on: date) -> str:
    """The day as a reader says it: by name within the last week, else by its date."""
    gap = (sent_on - d).days
    if gap <= 0:
        return "today"
    if gap == 1:
        return "yesterday"
    if 1 < gap < 7:
        return _WEEKDAYS[d.weekday()]
    return _date(d)


def _short_day(d: date, sent_on: date) -> str:
    """The day for a caption with little room: a weekday or a month cut to three letters."""
    gap = (sent_on - d).days
    if 1 < gap < 7:
        return _WEEKDAYS[d.weekday()][:3]
    if gap >= 7:
        return f"{d.day} {_MONTHS[d.month - 1][:3]}"
    return _day(d, sent_on)


def _trending_day(d: date, sent_on: date) -> str:
    """The day beside "Trending ·", where "yesterday" would leave no spare room in a tile."""
    if (sent_on - d).days == 1:
        return _WEEKDAYS[d.weekday()][:3]
    return _short_day(d, sent_on)


def _window(week: Week) -> str:
    """When what the mail calls new came: "this week", unless its window is longer."""
    if (week.sent_on - week.since).days <= 7:
        return "this week"
    return f"since {_date(week.since)}"


def _on_day(d: date, sent_on: date) -> str:
    said = _day(d, sent_on)
    return said if said in ("today", "yesterday") else f"on {said}"


def _noun(kinds: set[str], many: bool) -> str:
    noun = "film" if kinds == {"movie"} else "show" if kinds == {"tv"} else "title"
    return noun + ("s" if many else "")


def _named(titles: list[str]) -> str:
    """One or two titles by name; more than that, the first two and the rest as "more"."""
    if len(titles) == 1:
        return titles[0]
    if len(titles) == 2:
        return f"{titles[0]} and {titles[1]}"
    return f"{titles[0]}, {titles[1]} and more"


def _trimmed(week: Week) -> Week:
    """*week* with each title and reason cut to a length that takes no other's place."""

    def short(items: tuple[_Titled, ...]) -> tuple[_Titled, ...]:
        return tuple(replace(i, title=_cut(i.title, _MAX_TITLE)) for i in items)

    return replace(
        week,
        up_next=short(week.up_next),
        picks=tuple(
            replace(
                p, title=_cut(p.title, _MAX_TITLE), reason=p.reason and _cut(p.reason, _MAX_REASON)
            )
            for p in week.picks
        ),
        asked=short(week.asked),
        library=short(week.library),
        trending=short(week.trending),
    )


def _fits(html: str) -> bool:
    return len(html.encode()) + html.count("<a ") * _TRACKING_BYTES <= _MAX_BYTES


def render_week(template: Template, week: Week, *, site: str) -> str:
    """One person's weekly mail, small enough that no client cuts it short.

    When it is too long it gives up trending first, then the library's posters and those of
    what they asked for, then picks drawn in full (each still named), then the other shows up
    next; what is not drawn is counted. *site* is the base URL the mail's own pictures come
    from, "" when there is none.
    """
    week = _trimmed(week)
    sent_on = week.sent_on
    html = ""
    for up, picks, asked, library, trending in _FITS:
        html = template.render(
            week=week,
            subject=week_subject(week),
            preheader=week_preheader(week),
            site=site,
            up_next=week.up_next[:up],
            picks=week.picks[:picks],
            more_picks=week.picks[picks:],
            asked=week.asked[:asked],
            more_asked=len(week.asked[asked:]),
            library=week.library[:library],
            more_library=len(week.library[library:]),
            trending=week.trending[:trending],
            window=_window(week),
            day=lambda d: _day(d, sent_on),
            short_day=lambda d: _short_day(d, sent_on),
            trending_day=lambda d: _trending_day(d, sent_on),
            on_day=lambda d: _on_day(d, sent_on),
            number=_number,
            date=_date,
        )
        if _fits(html):
            break
    return html


def week_subject(week: Week) -> str:
    """The subject: what is most worth opening the mail for this week."""
    first = week.up_next[0] if week.up_next else None
    asked = len(week.asked)
    if week.invite:
        return "Tell mediaman what you like"
    # A line break or other control character in a title would make the header unsendable.
    if first and first.new_on:
        return f"New episode: {one_line(_cut(first.title, _MAX_TITLE))}"
    noun = _noun({a.media_type for a in week.asked}, asked > 1)
    if week.picks and asked:
        return f"New picks for you, and {_number(asked)} {noun} you asked for"
    if week.picks:
        return f"New picks for you {_window(week)}".replace("\xa0", " ")
    if asked:
        return f"{_number(asked).capitalize()} {noun} you asked for arrived"
    if week.library:
        rest = len(week.library) - 1
        title = one_line(_cut(week.library[0].title, _MAX_TITLE))
        return f"New in the library: {title}" + (f" and {rest} more" if rest else "")
    return "Your week on mediaman"


def week_preheader(week: Week) -> str:
    """The line a mail app shows beside the subject, saying what the subject does not."""
    first = week.up_next[0] if week.up_next else None
    if week.invite:
        said = "A quick check-in starts your own picks."
        if week.library:
            said += f" New at home {_window(week)}: {_named([i.title for i in week.library])}."
        return one_line(said)
    if first and first.new_on:
        return f"Episode {first.number} is here" + (
            ", plus new picks for you." if week.picks else "."
        )
    if first:
        return one_line(f"Up next: {first.title}, Season {first.season}, Episode {first.number}.")
    if week.picks:
        return one_line(f"First up: {week.picks[0].title}.")
    if week.asked:
        return one_line(f"{week.asked[0].title} is ready to watch.")
    return ""
