"""What a card says of its title while something brings it: what the button of the title's own page
says (``static/js/downloads/say.js`` and ``title/words.js``), but for how far it is and, of a film
not out yet, in fewer words."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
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


_SEARCHED: Final = frozenset({"searching", "stuck", "given_up"})
_STANDS_STILL: Final = frozenset({"downloading", "almost_ready", "queued", "waiting_for_space"})
_WORDS: Final[Mapping[str, tuple[str, str]]] = {
    "downloading": ("Downloading", "i-arrow-down"),
    "almost_ready": ("Nearly there", "i-check"),
    "waiting_for_space": (label(False), "i-hard-drive"),
    "queued": ("Getting it", "i-download"),
    "paused": ("On hold", "i-clock"),
}


def _search_words(item: titles.Item) -> str:
    told = item.get("told", "")
    if item.get("looking") or told in ("another", "turn"):
        return "Looking for a copy"
    # One whose folder takes no writing is not looked for, whatever the last search said.
    if told in ("news_server", "library_away") or item.get("asks"):
        return "On hold"
    if told in ("no_space", "unsure_no_space"):
        return label(False)
    return "Not available yet" if item.get("sought") else "Looking for a copy"


def _out(day: str | None, *, film: bool, at_home: bool) -> str:
    """When a title comes out, in the few words a poster has room for: "Home 1 Jun" or "Cinema
    1 Jun" of a film, "Out 25 Dec" of a show."""
    if day is None:
        return "Not out yet"
    said = format_day_month(datetime.fromisoformat(day))
    said = said.removesuffix(f" {now_utc().year}")
    if not film:
        return f"Out {said.replace(' ', chr(0xA0), 1)}"
    # The date never breaks, so a narrow poster takes two lines at most.
    return f"{'Home' if at_home else 'Cinema'} {said.replace(' ', chr(0xA0))}"


def _said(row: titles.Row, outage: str, setup: str, home: set[int]) -> Says | None:
    item, state = row.item, row.item["state"]
    if row.is_arrival and row.arrived_at and now_utc() - row.arrived_at <= titles.LISTED_WITHIN:
        return {"text": "Nearly there", "icon": "i-check", "arriving": True}
    if state == "needs_attention":
        # Held for a reason of its own, it is tried again, and then another copy is taken.
        text, icon = _WORDS["queued"]
        if item.get("stuck") == "room":
            text, icon = _WORDS["waiting_for_space"]
        elif item.get("stuck") == "disk":
            text, icon = _WORDS["paused"]
        return {"text": text, "icon": icon, "arriving": False}
    if state == "coming":
        kind, _, number = item["key"].partition("-")
        text = _out(item.get("day"), film=kind == "movie", at_home=_tmdb_id(number) in home)
        return {"text": text, "icon": "i-clock", "arriving": False}
    if state in _SEARCHED:
        if item.get("copy") and not (item.get("looking") or item.get("told") == "another"):
            return None  # it is here, and only no other copy of it has been found
        text, icon = _search_words(item), "i-magnifying-glass"
        if setup:
            text, icon = "Not looking yet", "i-clock"
    elif state in _WORDS:
        text, icon = _WORDS[state]
        if item.get("told") == titles.IN_LINE:
            text, icon = "Waiting its turn", "i-clock"
        if item.get("making"):
            text = label(True)
        if (outage and state in _STANDS_STILL) or (state == "downloading" and item.get("told")):
            text = "On hold"
    else:
        return None
    return {"text": text, "icon": icon, "arriving": False}


def _tmdb_id(number: str) -> int | None:
    return int(number) if number.isdecimal() else None


def as_told(says: Says, *, admin: bool) -> str:
    """The words, the same for everybody."""
    return says["text"]


def of_titles(conn: sqlite3.Connection) -> dict[str, Says]:
    """What is said of each title of the list of downloads, by "movie-<TMDB id>" or "tv-..."."""
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.metadata.refresh import home_dated_films

    found = titles.standing(conn)
    setup = setup_note(conn, "viewer") or ""
    home = home_dated_films(conn)
    said = {
        row.item["key"]: _said(row, found.outage, setup, home) for row in found.rows if row.media
    }
    return {key: words for key, words in said.items() if words is not None}
