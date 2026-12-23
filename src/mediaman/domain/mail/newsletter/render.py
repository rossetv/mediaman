"""Jinja2 environment, size fitting, and the subject and preheader of one person's weekly mail."""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from mediaman.domain.mail.sending import one_line
from mediaman.shared.format import length_text

from ._types import Arrived, Pick, Trending, UpNext, Week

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
_MAX_REASON = 200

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
# cut: (other shows up next, picks, posters of what is new, trending names).
_FITS = (
    (3, 3, 9, 4),
    (3, 3, 9, 0),
    (3, 3, 6, 0),
    (3, 3, 3, 0),
    (0, 3, 3, 0),
    (0, 0, 3, 0),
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


def _and(parts: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(parts[:-1]), parts[-1])))


def _first_sentences(text: str) -> str:
    """The whole sentences *text* begins with, as many as are read at a glance; its first words
    where even one is longer."""
    said = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        if len(said) + len(sentence) > _MAX_REASON:
            break
        said = f"{said} {sentence}".strip()
    return said or _cut(text.strip(), _MAX_REASON)


def _trimmed(week: Week) -> Week:
    """*week* with each title and reason cut to a length that takes no other's place."""

    def short(items: tuple[_Titled, ...]) -> tuple[_Titled, ...]:
        return tuple(replace(i, title=_cut(i.title, _MAX_TITLE)) for i in items)

    return replace(
        week,
        up_next=short(week.up_next),
        picks=tuple(
            replace(
                p, title=_cut(p.title, _MAX_TITLE), reason=p.reason and _first_sentences(p.reason)
            )
            for p in week.picks
        ),
        new=short(week.new),
        trending=short(week.trending),
    )


def _fits(html: str) -> bool:
    return len(html.encode()) + html.count("<a ") * _TRACKING_BYTES <= _MAX_BYTES


def _kind(item: Pick | Arrived) -> str:
    return "Film" if item.media_type == "movie" else "Show"


def _facts(item: Pick | Arrived) -> str:
    # A show's running time is of one episode, which says little of the show.
    minutes = item.runtime if isinstance(item, Pick) and item.media_type == "movie" else None
    length = length_text(minutes) if minutes else ""
    return " · ".join(filter(None, (_kind(item), str(item.year or ""), length)))


def cover_of(week: Week) -> UpNext | Arrived | None:
    """The title the mail opens with: the next episode, else the first of what is new they have
    not been told of. None when the check-in takes its place, or nothing is left to open with."""
    if week.invite:
        return None
    if week.up_next:
        return week.up_next[0]
    return next((a for a in week.new if not a.told), None)


def _lead(week: Week) -> dict[str, object] | None:
    if week.invite:
        return {"kind": "checkin", "url": week.links.taste}
    cover = cover_of(week)
    if cover is None:
        return None
    lead: dict[str, object] = {
        "title": cover.title,
        "play_url": cover.play_url,
        "url": cover.url,
        "poster_url": cover.poster_url,
        "band": week.band,
    }
    if isinstance(cover, Arrived):
        others = [a for a in week.new if a is not cover]
        also = others[0] if len(others) == 1 else None
        return {**lead, "kind": "new", "facts": _facts(cover), "also": also}
    line = f"Season {cover.season}, episode {cover.number}"
    if cover.episode_title:
        line += f": {cover.episode_title}"
    note = f"New {_on_day(cover.new_on, week.sent_on)}" if cover.new_on else ""
    if not note and cover.seen_number and cover.seen_on:
        season = f"season {cover.seen_season}, " if cover.seen_season != cover.season else ""
        on = _on_day(cover.seen_on, week.sent_on)
        note = f"You saw {season}episode {cover.seen_number} {on}"
    return {**lead, "kind": "next", "line": line, "note": note}


def _pick_action(pick: Pick) -> tuple[str, str]:
    """What the button of a pick does, and where it leads: get it, play it, or open it where it
    is here already; one on its way has none."""
    if pick.download_state == "in_library":
        return ("play", pick.play_url) if pick.play_url else ("open", pick.url)
    if pick.download_state in (None, "partial"):
        return ("get", pick.download_url) if pick.download_url else ("open", pick.url)
    return "way", ""


def _dates(week: Week) -> str:
    """The days the mail covers: "Your week, 2 to 9 March"."""
    since, to = week.since, week.sent_on
    first = str(since.day) if (since.year, since.month) == (to.year, to.month) else _date(since)
    return f"Your week, {first} to {_date(to)}"


def render_week(template: Template, week: Week, *, site: str) -> tuple[str, int]:
    """One person's weekly mail, small enough that no client cuts it short, and how many of their
    picks it draws, the first ones.

    When it is too long it gives up trending first, then posters of what is new, picks, and the
    other shows up next; what is not drawn is counted. *site* is the base URL the mail's own
    pictures come from, "" when there is none.
    """
    week = _trimmed(week)
    lead = _lead(week)
    also = lead.get("also") if lead else None
    cover = cover_of(week)
    wall = [a for a in week.new if a is not cover and a is not also]
    html, picks = "", 0
    for up, picks, new, trending in _FITS:
        html = template.render(
            subject=week_subject(week),
            preview=week_preheader(week),
            site=site,
            dates=_dates(week),
            lead=lead,
            up_next=[
                {
                    "title": u.title,
                    "caption": f"S{u.season} E{u.number}" + (" · New" if u.new_on else ""),
                    "play_url": u.play_url,
                    "url": u.url,
                    "poster_url": u.poster_url,
                }
                for u in week.up_next[1 : up + 1]
                if not week.invite
            ],
            new_title=f"New {_window(week)}",
            new=[
                {
                    "title": a.title,
                    "mark": "You asked" if a.asked else "Trending" if a.trending else _kind(a),
                    "url": a.url,
                    "play_url": a.play_url,
                    "poster_url": a.poster_url,
                }
                for a in wall[:new]
            ],
            new_more=len(wall[new:]),
            waiting=week.asked_earlier,
            waiting_since=_date(week.asked_since) if week.asked_since else "",
            picks=[
                {
                    "title": p.title,
                    "facts": _facts(p),
                    "reason": p.reason or "",
                    "url": p.url,
                    "poster_url": p.poster_url,
                    **dict(zip(("action", "action_url"), _pick_action(p), strict=True)),
                }
                for p in week.picks[:picks]
            ],
            picks_more=len(week.picks[picks:]),
            picks_url=week.links.picks,
            trending=week.trending[:trending],
            home_url=week.links.home,
            settings_url=week.links.settings,
            stop_url=week.links.unsubscribe,
        )
        if _fits(html):
            break
    return html, min(picks, len(week.picks))


def _news(week: Week) -> list[Arrived]:
    """What is new and no ready mail told them of."""
    return [a for a in week.new if not a.told]


def _and_more(titles: list[str]) -> str:
    """One or two titles by name; more than that, the first and the number of the rest."""
    # A line break or other control character in a title would make the header unsendable.
    names = [one_line(_cut(t, _MAX_TITLE)) for t in titles]
    return _and(names) if len(names) < 3 else f"{names[0]} and {len(names) - 1} more"


def week_subject(week: Week) -> str:
    """The subject: what is most worth opening the mail for this week."""
    first = week.up_next[0] if week.up_next else None
    if week.invite:
        return "What do you like to watch?"
    if first and first.new_on:
        return f"{one_line(_cut(first.title, _MAX_TITLE))} has a new episode"
    if news := _news(week):
        return f"New: {_and_more([a.title for a in news])}"
    if week.picks:
        return f"Picked for you: {_and_more([p.title for p in week.picks])}"
    return "Your week on mediaman"


def week_preheader(week: Week) -> str:
    """The line a mail app shows beside the subject, saying what the subject does not."""
    first = week.up_next[0] if week.up_next else None
    news = _news(week)
    picks = f"{len(week.picks)} pick{'' if len(week.picks) == 1 else 's'}" if week.picks else ""
    if week.invite or (first and first.new_on):
        asked = 0 if week.invite else sum(a.asked for a in week.new)
        rest = len(week.new) - asked
        also = [
            f"{asked} you asked for {'is' if asked == 1 else 'are'} here" if asked else "",
            f"{rest} {'more ' if asked else ''}new title{'' if rest == 1 else 's'}" if rest else "",
            picks,
        ]
        said = "One minute of questions, and the picks become yours. " if week.invite else ""
        parts = [part for part in also if part]
        return f"{said}{f'Also: {_and(parts)}.' if parts else ''}".strip()
    if news:
        count, noun = len(news), _noun({a.media_type for a in news}, len(news) > 1)
        said = f"{_number(count).capitalize()} new {noun} in the library."
        return f"{said} Also: {picks}." if picks else said
    return f"{picks[0].upper()}{picks[1:]} for you." if picks else ""
