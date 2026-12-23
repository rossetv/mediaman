"""What a card says of its title while something brings it: what the button of the title's own page
says (``static/js/downloads/say.js`` and ``title/words.js``), but for how far it is."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Final, TypedDict

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.space import label
from mediaman.domain.setup.progress import setup_note
from mediaman.shared.format import format_day_month
from mediaman.shared.time import now_utc


class Says(TypedDict):
    text: str
    icon: str
    #: It is in place and only for Plex to list: nothing to say of a title Plex has.
    arriving: bool


# What stands still while downloading is stopped, as the list has it (``say.js``, ``MOVES``).
_MOVES: Final = frozenset({"finding", "waiting", "getting", "room"})
_ELEVEN_MONTHS: Final = timedelta(days=334)
_SEARCHED: Final = frozenset({"searching", "stuck", "given_up"})
_STANDS_STILL: Final = frozenset({"downloading", "almost_ready", "queued", "waiting_for_space"})
# The word for where a title stands (``waiting.WaitState``), as the list's rows have it
# (``say.js``, ``tell``).
_WAIT: Final[Mapping[str, str]] = {
    "finding": "Finding it…",
    "waiting": "Waiting its turn",
    "getting": "Getting it",
    "placing": "Almost ready",
    "looking": "Still looking",
}
_WORDS: Final[Mapping[str, tuple[str, str]]] = {
    "downloading": ("Downloading", "i-arrow-down"),
    "almost_ready": (_WAIT["placing"], "i-check"),
    "waiting_for_space": (label(False), "i-hard-drive"),
    "queued": (_WAIT["waiting"], "i-clock"),
    "paused": ("On hold", "i-clock"),
}


def _search_words(item: titles.Item) -> str:
    told = item.get("told", "")
    word = _WAIT["finding" if item.get("wait") == "finding" else "looking"]
    if item.get("looking") or told in ("another", "turn"):
        return word
    # One whose folder takes no writing is not looked for, whatever the last search said.
    if told in ("news_server", "library_away") or item.get("asks"):
        return "On hold"
    if told in ("no_space", "unsure_no_space"):
        return label(False)
    return word


def date_words(kind: str, day: str | date | None, *, at_home: bool, short: bool = False) -> str:
    """When a title comes out, the same wherever it is said: "At home from 14 Dec" of a film
    (*kind* "movie" or "film") where *day* is its home date, "In cinemas from 14 Dec" where only
    its cinema date is known, "Out 14 Dec" of a show. *short*, for the narrow poster of a card,
    says "Home 14 Dec" and "Cinema 14 Dec". The year only where the day is not in the coming
    eleven months, as without it the date would read as another one."""
    if day is None:
        return "Not out yet"
    on = date.fromisoformat(day) if isinstance(day, str) else day
    number, month, year = format_day_month(datetime(on.year, on.month, on.day, tzinfo=UTC)).split()
    today = now_utc().date()
    # The date never breaks, so a narrow poster takes two lines at most.
    said = f"{number}\xa0{month}"
    if not today <= on < today + _ELEVEN_MONTHS:
        said += f"\xa0{year}"
    if kind not in ("movie", "film"):
        return f"Out {said}"
    if short:
        return f"{'Home' if at_home else 'Cinema'} {said}"
    return f"{'At home from' if at_home else 'In cinemas from'} {said}"


def _by_wait(item: titles.Item, outage: str) -> tuple[str, str] | None:
    """The words for where *item* stands, as the list's row of it has them; None where how far
    it is, or its day, says more."""
    wait = item.get("wait", "")
    if wait == "hold" or (wait in _MOVES and outage not in ("", "filing")):
        return _WORDS["paused"]
    if wait == "room":
        return label(bool(item.get("making"))), "i-hard-drive"
    icons = {"finding": "i-magnifying-glass", "waiting": "i-clock", "getting": "i-download"}
    if wait in icons:
        return _WAIT[wait], icons[wait]
    return (_WAIT[wait], "i-magnifying-glass") if wait == "looking" else None


def _said(row: titles.Row, outage: str, setup: str, home: set[int]) -> Says | None:
    item, state = row.item, row.item["state"]
    if row.is_arrival and row.arrived_at and now_utc() - row.arrived_at <= titles.LISTED_WITHIN:
        return {"text": _WAIT["placing"], "icon": "i-check", "arriving": True}
    if state == "needs_attention":
        # Held for a reason of its own, it is tried again, and then another copy is taken.
        text, icon = _WAIT["getting"], "i-download"
        if item.get("stuck") == "room":
            text, icon = _WORDS["waiting_for_space"]
        elif item.get("stuck") == "disk":
            text, icon = _WORDS["paused"]
        text, icon = _by_wait(item, outage) or (text, icon)
        return {"text": text, "icon": icon, "arriving": False}
    if state == "coming":
        at_home = row.media is not None and row.media.tmdb_id in home
        text = date_words(item["kind"], item.get("day"), at_home=at_home, short=True)
        return {"text": text, "icon": "i-clock", "arriving": False}
    if state in _SEARCHED:
        if item.get("copy") and not (item.get("looking") or item.get("told") == "another"):
            return None  # it is here, and only no other copy of it has been found
        text, icon = _search_words(item), "i-magnifying-glass"
        if setup:
            return {"text": "Not looking yet", "icon": "i-clock", "arriving": False}
    elif state in _WORDS:
        text, icon = _WORDS[state]
        if item.get("making"):
            text = label(True)
        if (outage and state in _STANDS_STILL) or (state == "downloading" and item.get("told")):
            text = "On hold"
    else:
        return None
    text, icon = _by_wait(item, outage) or (text, icon)
    return {"text": text, "icon": icon, "arriving": False}


def as_told(says: Says, *, admin: bool) -> str:
    """The words, the same for everybody."""
    return says["text"]


def of_titles(conn: sqlite3.Connection) -> dict[str, Says]:
    """What is said of each title of the list of downloads, by "movie-<TMDB id>" or "tv-..."."""
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.metadata.refresh import home_dated_films

    found = titles.standing(conn)
    home = home_dated_films(conn)
    setup = setup_note(conn, "viewer") or ""
    said = {
        row.item["key"]: _said(row, found.outage, setup, home) for row in found.rows if row.media
    }
    return {key: words for key, words in said.items() if words is not None}
