"""What a card says of its title while something brings it: what the button of the title's own page
says (``static/js/downloads/say.js`` and ``title/words.js``), but for how far it is."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Final, TypedDict

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.space import label
from mediaman.domain.setup.progress import setup_note


class Says(TypedDict):
    text: str
    icon: str
    #: Only a person can put it right: an admin is told "Needs you" instead of ``text``.
    stuck: bool
    #: It is in place and only for Plex to list: nothing to say of a title Plex has.
    arriving: bool


_SEARCHED: Final = frozenset({"searching", "stuck", "given_up"})
_STANDS_STILL: Final = frozenset({"downloading", "almost_ready", "queued", "waiting_for_space"})
_WORDS: Final[Mapping[str, tuple[str, str]]] = {
    "downloading": ("Downloading", "i-arrow-down"),
    "almost_ready": ("Nearly there", "i-check"),
    "waiting_for_space": (label(False), "i-hard-drive"),
    "queued": ("Up next", "i-clock"),
    "paused": ("Paused", "i-clock"),
}


def _search_words(item: titles.Item) -> str:
    told = item.get("told", "")
    if item.get("looking") or told == "another":
        return "Looking for a copy"
    # One whose folder waits for a yes is not looked for, whatever the last search said.
    if told == "news_server" or item.get("asks"):
        return "On hold"
    if told == "turn":
        return "Not looked for yet"
    if item["state"] == "given_up":
        return "Couldn’t find it"
    return "Last copy failed" if told == "failed" else "Not found yet"


def _said(row: titles.Row, outage: str, setup: str) -> Says | None:
    item, state = row.item, row.item["state"]
    if "kept" in item and state == "needs_attention":
        # For anyone but an admin a title is still looked for while only a release was found, and
        # what takes the place of a file that plays waits for room as if nothing was asked.
        seen = row.for_viewers or item
        if seen.get("by_itself"):
            text = _WORDS["waiting_for_space"][0]
        elif seen.get("stuck"):
            text = "Delayed"
        else:
            text = "Not looking yet" if setup else _search_words(seen)
        return {"text": text, "icon": "i-circle-exclamation", "stuck": True, "arriving": False}
    if row.is_arrival:
        return {"text": "Nearly there", "icon": "i-check", "stuck": False, "arriving": True}
    if state == "needs_attention" or (state == "paused" and item.get("stuck")):
        # What takes the place of a file that plays goes on by itself, as its page says: only
        # Downloads asks about it, where a press can make the room.
        if item.get("by_itself"):
            text, icon = _WORDS["waiting_for_space"]
            return {"text": text, "icon": icon, "stuck": False, "arriving": False}
        return {"text": "Delayed", "icon": "i-circle-exclamation", "stuck": True, "arriving": False}
    if state in _SEARCHED:
        if item.get("copy") and not (item.get("looking") or item.get("told") == "another"):
            return None  # it is here, and only no other copy of it has been found
        text, icon = _search_words(item), "i-magnifying-glass"
        if setup:
            text, icon = "Not looking yet", "i-clock"
    elif state in _WORDS:
        text, icon = _WORDS[state]
        if item.get("making"):
            text = label(True)
        if (outage and state in _STANDS_STILL) or (state == "downloading" and item.get("told")):
            text = "On hold"
    else:
        return None
    return {"text": text, "icon": icon, "stuck": False, "arriving": False}


def as_told(says: Says, *, admin: bool) -> str:
    return "Needs you" if says["stuck"] and admin else says["text"]


def of_titles(conn: sqlite3.Connection) -> dict[str, Says]:
    """What is said of each title of the list of downloads, by "movie-<TMDB id>" or "tv-..."."""
    found = titles.standing(conn)
    setup = setup_note(conn, "viewer") or ""
    said = {row.item["key"]: _said(row, found.outage, setup) for row in found.rows if row.media}
    return {key: words for key, words in said.items() if words is not None}
