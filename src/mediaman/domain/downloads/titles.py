"""Downloads as one list, a row a title: what every page is told of what is on its way.

A title is built once for everybody and held a few seconds; what one person may see of it is
told at each read.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NotRequired, TypedDict

from mediaman.domain.downloads.queue import DownloadsResponse
from mediaman.domain.engine.api import QueueItem, TitleKey

#: Where a row stands, in the order the list shows them.
Group = Literal["needs", "ready", "way", "looking", "coming", "back"]
State = Literal[
    "downloading",
    "almost_ready",
    "needs_attention",
    "waiting_for_space",
    "paused",
    "queued",
    "searching",
    "stuck",
    "given_up",
    "coming",
    "ready",
    "kept",
    "tried",
]
#: What a button of a row does; a row's ``can`` names only what would work now.
Press = Literal["stop", "another", "smaller", "resume", "look", "room", "remove", "clear", "forget"]


class Size(TypedDict):
    """Bytes of the download that lands first; ``done`` is None when not known."""

    done: int | None
    total: int


class Episode(TypedDict):
    n: int
    name: str
    state: Literal["ready", "moving", "waits"]
    play: str | None


class Item(TypedDict):
    """A row as a page is told it. A viewer's has no key of who, why, part, size, seasons,
    next_look, last_look or room."""

    key: str
    group: Group
    state: State
    kind: Literal["film", "show"]
    title: str
    href: str
    poster_url: str
    percent: int | None
    minutes: int | None
    #: The one season all of it is in, else None; ``episode`` when just one is on its way.
    season: int | None
    episode: int | None
    #: Episodes there, and that should be there by now, of that season.
    ready: int
    of: int
    play: str | None
    mine: bool
    can: list[Press]
    stuck: NotRequired[Literal["room", "paused", "other", "admin"]]
    why: NotRequired[str]
    part: NotRequired[str]
    room: NotRequired[dict[str, object]]
    told: NotRequired[str]
    looking: NotRequired[bool]
    since: NotRequired[str]
    next_look: NotRequired[str]
    last_look: NotRequired[str]
    copy: NotRequired[Literal["better", "another"]]
    day: NotRequired[str]
    arriving: NotRequired[bool]
    at: NotRequired[str]
    who: NotRequired[list[str]]
    size: NotRequired[Size]
    seasons: NotRequired[list[dict[str, int]]]
    episodes: NotRequired[list[Episode]]


@dataclass(frozen=True)
class Row:
    """A row before it is told to anyone, with what a press on it acts on."""

    item: Item
    #: None of a download kept for a video nobody could place.
    media: TitleKey | None
    downloads: tuple[QueueItem, ...] = ()
    searches: tuple[QueueItem, ...] = ()


_lock = threading.Lock()
_generation = 0


def built_generation() -> int:
    """Which build of the queue is current: a build held from an earlier one is stale."""
    with _lock:
        return _generation


def forget_built() -> None:
    """Say that what was just done has changed the queue, so the one the pages hold is stale,
    and so is any build still under way."""
    global _generation
    with _lock:
        _generation += 1


def gather(
    response: DownloadsResponse,
    kept: Sequence[dict[str, object]],
    tried: Sequence[dict[str, object]],
    now: datetime,
) -> list[Row]:
    """A row a title of *response*, the queue's cards, of the *kept* downloads and of the
    *tried* replacements, in the list's order."""
    raise NotImplementedError


def find(conn: sqlite3.Connection, secret_key: str, key: str) -> Row | None:
    """The row *key* of a current build, for a press on it: None when there is none."""
    raise NotImplementedError


def answer(
    conn: sqlite3.Connection, secret_key: str, username: str, *, admin: bool
) -> dict[str, object]:
    """The body of GET /api/downloads: what *username* may see of the list."""
    raise NotImplementedError
