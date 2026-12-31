"""Downloads as one list, a row a title: what every page is told of what is on its way.

The rows are built once for everybody and held a few seconds; what one person may see of them,
and which of it they have watched, is told at each read. No page works out a state, a percent
or a time of its own.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal, NotRequired, TypedDict, cast, get_args

from mediaman.domain.downloads.queue import (
    DownloadsResponse,
    build_downloads_response,
    goes_on_at,
)
from mediaman.domain.downloads.queue.from_engine import label_films, not_out_yet
from mediaman.domain.downloads.space import Space, is_making
from mediaman.domain.downloads.strip import HOLD_S, STUCK_AFTER_SEARCHES
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    CLIENT_PAUSED,
    NO_ROOM,
    Asks,
    Engine,
    EngineError,
    EpisodeRef,
    EpisodeState,
    Event,
    EventKind,
    QueueItem,
    QueueStatus,
    TitleKey,
    TitleStatus,
    UnknownTitle,
)
from mediaman.domain.engine.current import DOWNLOADS_OFF, STARTING
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.library import catalog
from mediaman.domain.library.metadata.tmdb import TmdbClient
from mediaman.domain.setup.progress import setup_note
from mediaman.shared.format import seconds_to_fetch, whole_minutes
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.shared.title_path import title_path
from mediaman.shared.title_states import most_telling

#: How long what arrived stays in the list.
READY_FOR = timedelta(hours=24)
#: How far back a try for another copy is read.
_TRIED_FOR = timedelta(hours=24)
#: How long what is in its place counts as arriving while Plex does not list it.
LISTED_WITHIN = timedelta(minutes=10)
#: The downloads of a show are one go, whose progress is told, while no longer than this passes
#: between one landing and the next.
_ONE_GO = timedelta(hours=6)
#: How far back what has landed of a go is read.
_LANDED_FOR = timedelta(days=7)
# How long a poster lookup waits on TMDB; the build waits less (catalog.hold_posters).
_TMDB_TIMEOUT_S = 3.0

#: Where a row stands, in the order the list shows them.
Group = Literal["ready", "way", "looking", "coming", "back"]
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
]
#: What a button of a row does; a row's ``can`` names only what would work now.
Press = Literal[
    "stop", "another", "look", "forget",
]  # fmt: skip
Kind = Literal["film", "show"]
Stuck = Literal["room", "disk", "other", "admin"]
#: What holds a title up, of the things an admin can see to.
Held = Literal["limit", "disk", "nzbget"]
# What only an admin is told of a title, beside what a row says of how it stands.
_ADMIN_FACTS = ("indexer", "askers", "failure", "held")

_GROUPS: tuple[Group, ...] = get_args(Group)
# Within "way": what moves, then what waits. A viewer's stuck title stands here too.
_WAY: tuple[State, ...] = (
    "almost_ready",
    "downloading",
    "needs_attention",
    "waiting_for_space",
    "paused",
    "queued",
    "searching",
    "stuck",
    "given_up",
)
_SEARCHED: frozenset[State] = frozenset({"searching", "stuck", "given_up"})
# Which of a title's stuck parts speaks for it: what only a person can put right first.
_STUCK: tuple[Stuck, ...] = ("other", "room", "disk")

# Not begun, or not going on: so it stays while its library disk is away.
_STANDS = frozenset({QueueStatus.QUEUED, QueueStatus.PAUSED})
_NO_DISK = "The library’s disk isn’t connected. It goes on once the disk is back."
_STATUS_STATES: Mapping[QueueStatus, State] = {
    QueueStatus.DOWNLOADING: "downloading",
    QueueStatus.QUEUED: "queued",
    QueueStatus.PAUSED: "paused",
    QueueStatus.IMPORTING: "almost_ready",
    QueueStatus.NEEDS_ATTENTION: "needs_attention",
}

# What a page is told of how the last search ended, by the engine's word for it.
_TOLD = {
    word: word
    for word in (
        "none_found",
        "none_taken",
        "unnamed_packs",
        "no_space",
        "unsure_no_space",
        "daily_limit",
        "unavailable",
        "client_busy",
        "library_away",
        "not_fetched",
        "unheard",
        "failed",
        "another",
    )
} | {"grab_failed": "not_fetched", "grabbed": "failed"}  # nothing is on its way: it failed
# How a search ends whose find could not be sent, and what is told of it while NZBGet's news server
# is why: it goes on by itself once the server answers.
_NOT_SENT = "client_busy"
_HELD_UP = "news_server"
# The same while NZBGet is still to be told of a new disk.
_SETTING_UP = "disk_setup"
#: Found, and waits while as many of its title download as may at once: the engine's word, and
#: what is told of it.
IN_LINE = "in_line"
# What is told of a search that was answered and brought nothing.
_CAME_TO_NOTHING = frozenset(
    {
        "none_found",
        "none_taken",
        "unnamed_packs",
        "failed",
    }
)
# The fields every row has, and those a viewer's may have besides ``stuck``.
_ALWAYS = (
    "key",
    "group",
    "state",
    "kind",
    "title",
    "href",
    "poster_url",
    "percent",
    "minutes",
    "season",
    "episode",
    "ready",
    "of",
    "play",
    "mine",
    "can",
)
_VIEWER_MAY = (
    "told", "looking", "sought", "next_look", "since", "day", "arriving", "at", "copy", "episodes", "making", "left",
    "coming", "comes", "wait",
)  # fmt: skip


class Size(TypedDict):
    """Bytes of the download that lands first; ``done`` is None when not known."""

    done: int | None
    total: int


class Episode(TypedDict):
    n: int
    name: str
    state: Literal["ready", "moving", "waits"]
    play: str | None


class Indexer(TypedDict):
    id: int
    name: str


class Asker(TypedDict):
    id: int
    name: str


class Item(TypedDict):
    """A row as a page is told it. A viewer's has no key of who, why, part, size, seasons,
    last_look, room, indexer, askers, failure or held."""

    key: str
    group: Group
    state: State
    kind: Kind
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
    stuck: NotRequired[Stuck]
    why: NotRequired[str]
    #: ``Asks`` of its library's folder; a viewer's has "" for the page.
    asks: NotRequired[dict[str, str]]
    part: NotRequired[str]
    room: NotRequired[dict[str, object]]
    told: NotRequired[str]
    looking: NotRequired[bool]
    #: Of what is looked for: whether a search of it has really ended with nothing. Until then it
    #: is still looked for, whatever put its searches off.
    sought: NotRequired[bool]
    since: NotRequired[str]
    next_look: NotRequired[str]
    last_look: NotRequired[str]
    copy: NotRequired[Literal["better", "another"]]
    #: Titles are going now for the room it waits for.
    making: NotRequired[bool]
    day: NotRequired[str]
    #: Where it stands, as ``waiting.WaitState`` names it.
    wait: NotRequired[str]
    #: Of one with something not out yet: when that comes, in words (``card_words.date_words``).
    comes: NotRequired[str]
    arriving: NotRequired[bool]
    at: NotRequired[str]
    who: NotRequired[list[str]]
    #: An admin's, always there on theirs: the indexer its download is from, None where not
    #: known; everyone who asked for it; why it failed, "" where it did not; what holds it.
    indexer: NotRequired[Indexer | None]
    askers: NotRequired[list[Asker]]
    failure: NotRequired[str]
    held: NotRequired[Held | None]
    size: NotRequired[Size]
    #: Of a show with several downloads: until all of them are in, None while a part of it stands
    #: still or is looked for, and how many episodes come by themselves. ``percent`` is then of all
    #: of it, and ``minutes`` of the first to land.
    left: NotRequired[int | None]
    coming: NotRequired[int]
    seasons: NotRequired[list[dict[str, int]]]
    episodes: NotRequired[list[Episode]]


@dataclass(frozen=True)
class Part:
    """One download of a title, or what is searched for or awaited of its film or a season."""

    state: State
    episodes: tuple[EpisodeRef, ...] = ()
    percent: int | None = None
    minutes: int | None = None
    size: Size | None = None
    added: float = 0.0
    #: Of a show something of which has landed lately: since when it has been looked for, though a
    #: download of it was taken only later; None where not known, or for another copy.
    wanted: float | None = None
    stuck: Stuck | None = None
    why: str = ""
    told: str = ""
    #: Set where mediaman could not write to its library's folder when it was chosen.
    asks: Asks | None = None
    another: bool = False
    #: It is to take the place of a file that is there, which plays meanwhile.
    replaces: bool = False
    #: Those of its episodes that are there already.
    here: frozenset[EpisodeRef] = frozenset()
    room: dict[str, object] | None = None
    #: Short of room that no title goes for, whoever asks.
    costs_none: bool = False
    looking: bool = False
    #: A search of it has ended.
    searched: bool = False
    #: One of them ended with nothing.
    sought: bool = False
    since: datetime | None = None
    last_look: datetime | None = None
    next_look: datetime | None = None
    day: date | None = None
    download: QueueItem | None = None
    search: QueueItem | None = None


@dataclass(frozen=True)
class Row:
    """A row before it is told to anyone, with what a press on it acts on."""

    #: All an admin is told, but for whose it is and what they may play.
    item: Item
    media: TitleKey
    downloads: tuple[QueueItem, ...] = ()
    searches: tuple[QueueItem, ...] = ()
    parts: tuple[Part, ...] = ()
    #: The episodes that came in the last day, and when the newest of the title did.
    arrived: frozenset[EpisodeRef] = frozenset()
    arrived_at: datetime | None = None
    #: What plays, by rating key: a film's (as episode 0), or each ready episode of a show's.
    plays: tuple[tuple[int, str], ...] = ()
    #: Those of them whose file cannot be read now.
    away: frozenset[int] = frozenset()
    #: Of a show, what has landed that its progress counts.
    landed: tuple[Event, ...] = ()
    year: int | None = None
    #: Of a show, each episode the engine knows, and by season the rating key of each that plays.
    listed: tuple[EpisodeState, ...] = ()
    keys: Mapping[int, Mapping[int, str]] = field(default_factory=dict)

    @property
    def is_arrival(self) -> bool:
        """Whether nothing of it is on its way: it is listed only for what arrived."""
        return not self.parts and self.arrived_at is not None


@dataclass(frozen=True)
class Built:
    """What one build read, for everybody."""

    #: The queue's cards, for what reads them by download.
    response: DownloadsResponse
    rows: tuple[Row, ...] = ()
    #: "", off, starting, engine, client or paused; see `told_outage` for a viewer's.
    outage: str = ""
    #: By download ref, the indexer it was taken from, where that is still known.
    indexers: Mapping[str, Indexer] = field(default_factory=dict)
    #: By search ref, why the last download of what it searches for failed.
    failures: Mapping[str, str] = field(default_factory=dict)
    #: The keys of the rows that wait for room a disk's daily limit holds back.
    limited: frozenset[str] = frozenset()


# --- gathering --------------------------------------------------------------------------------


def _lands(part: Part) -> tuple[bool, int, int]:
    """The order in which parts land: fewest minutes, else furthest along."""
    return part.minutes is None, part.minutes or 0, -(part.percent or 0)


def _epoch(at: datetime | None) -> float:
    return at.timestamp() if at else 0.0


def _download_part(
    q: QueueItem,
    room: Mapping[str, tuple[bool, dict[str, object]]],
    outage: str,
    *,
    server_down: bool,
    there: Collection[EpisodeRef] = (),
) -> Part:
    waiting, needed = room.get(q.ref, (False, None))
    # A file came by another way since it was asked for. What is being filed is there by itself.
    filing = q.status is QueueStatus.IMPORTING
    here = frozenset(e for e in q.episodes if q.replaces_existing or (e in there and not filing))
    replaces = q.replaces_existing or (bool(here) and here.issuperset(q.episodes))
    state: State = "waiting_for_space" if waiting else _STATUS_STATES[q.status]
    stuck: Stuck | None = None
    why = ""
    if state == "needs_attention":
        stuck = "room" if q.attention == NO_ROOM else "disk" if q.disk_away else "other"
        why = "" if stuck == "room" else q.attention
    # One paused by itself is resumed, or given up for another, without anybody.
    elif state == "paused" and outage != "paused":
        state = "queued"
    started = state in ("downloading", "paused", "almost_ready")
    # One held or waiting may have fetched any of it, and says so where it has.
    started = started or (state in ("needs_attention", "waiting_for_space") and q.progress > 0)
    seconds = q.seconds_left if state == "downloading" and not outage else None
    left = min(max(q.remaining_bytes, 0), q.size_bytes)
    size: Size | None = None
    if started and q.size_bytes > 0:
        size = {"done": q.size_bytes - left, "total": q.size_bytes}
    return Part(
        state=state,
        episodes=q.episodes,
        percent=100 if state == "almost_ready" else q.progress if started else None,
        minutes=None if seconds is None else whole_minutes(seconds),
        size=size,
        added=_epoch(q.added_at),
        stuck=stuck,
        why=why,
        asks=q.asks,
        told=_HELD_UP if server_down and state == "downloading" else "",
        another=replaces and (q.asked or not q.replaces_existing),
        replaces=replaces,
        here=here,
        room=needed if waiting or stuck == "room" else None,
        download=q,
        costs_none=q.costs_none,
    )


def _search_part(
    q: QueueItem,
    room: Mapping[str, tuple[bool, dict[str, object]]],
    *,
    unsent: str,
    costs_none: bool = False,
    replaces: bool = False,
    there: Collection[EpisodeRef] = (),
    goes_on: datetime | None = None,
) -> Part:
    waiting, needed = room.get(q.ref, (False, None))
    here = frozenset(e for e in q.episodes if replaces or e in there)
    replaces = replaces or (bool(here) and here.issuperset(q.episodes))
    state: State = (
        "given_up" if q.gave_up else "stuck" if q.searches >= STUCK_AFTER_SEARCHES else "searching"
    )
    told = unsent if unsent and q.outcome == _NOT_SENT else _TOLD.get(q.outcome, "")
    part = Part(
        state=state,
        episodes=q.episodes,
        added=_epoch(q.searching_since),
        told=told,
        asks=q.asks,
        looking=q.looking,
        sought=q.sought or q.gave_up or told in _CAME_TO_NOTHING,
        searched=q.searches > 0 or told not in ("", "another"),
        since=q.searching_since,
        last_look=q.last_searched_at,
        # While no searches are left, none is made before there are.
        next_look=max(filter(None, (q.next_search_at, goes_on)), default=None),
        search=q,
        replaces=replaces,
        here=here,
    )
    if q.outcome == IN_LINE and not q.asks:
        # On its way as much as one queued: nothing is looked for, or missing.
        return replace(
            part, state="queued", told=IN_LINE, looking=False, sought=False, next_look=None
        )
    if q.attention != NO_ROOM:
        return part
    if waiting:
        return replace(part, state="waiting_for_space", told="", room=needed)
    return replace(
        part,
        state="needs_attention",
        stuck="room",
        told="no_space",
        room=needed,
        costs_none=costs_none,
    )


def _part_name(episodes: Sequence[EpisodeRef]) -> str:
    seasons = {e.season for e in episodes}
    if len(episodes) == 1:
        return f"Episode {episodes[0].number}"
    if len(seasons) == 1:
        season = seasons.pop()
        return f"Season {season}" if season else "Specials"
    return f"{len(seasons)} seasons"


def _full_name(episodes: Sequence[EpisodeRef]) -> str:
    """Which part of a show *episodes* are, in full; "" of a film."""
    seasons = {e.season for e in episodes}
    if len(seasons) != 1:
        return "Several seasons" if seasons else ""
    season = seasons.pop()
    if len(episodes) > 1:
        return f"Season {season}" if season else "Specials"
    number = episodes[0].number
    return f"Season {season}, episode {number}" if season else f"Special {number}"


def _why(part: Part) -> str:
    """Why *part* is stuck, as a sentence that says of itself which episode it is about."""
    why, place = part.why, _full_name(part.episodes)
    if not why:
        return ""
    end = "" if why.endswith((".", "!", "?")) else "."
    if why.startswith("it "):
        # The reason of a video, whose name is told beside it elsewhere.
        video = f"A video of {place[0].lower()}{place[1:]}" if place else "The video"
        return f"{place if len(part.episodes) == 1 else video}{why[2:]}{end}"
    if place:
        return f"{place}: {why}{end}"
    # The name of mediaman has a small letter everywhere.
    first = why[0] if why.startswith("mediaman") else why[0].upper()
    return f"{first}{why[1:]}{end}"


def _can(state: State, parts: Sequence[Part]) -> list[Press]:
    """The presses that would work on a title of *parts* now."""
    downloads = [p for p in parts if p.download is not None]
    can: list[Press] = []
    if any(p.stuck == "other" for p in downloads):
        can.append("another")
    # A search that found no room is looked for again once there is some.
    searched = any(p.search and (state in _SEARCHED or p.stuck == "room") for p in parts)
    if searched and not any(p.looking for p in parts):
        can.append("look")
    # What is being put in its place can no longer be stopped; what is still unpacked, or waits, can.
    if any(p.state != "almost_ready" or (p.download and p.download.stoppable) for p in parts):
        can.append("stop")
    return can


def _blank(key: str, kind: Kind, title: str, group: Group, state: State) -> Item:
    return {
        "key": key,
        "group": group,
        "state": state,
        "kind": kind,
        "title": title,
        "href": "",
        "poster_url": "",
        "percent": None,
        "minutes": None,
        "season": None,
        "episode": None,
        "ready": 0,
        "of": 0,
        "play": None,
        "mine": False,
        "can": [],
    }


def _numbers(
    item: Item,
    episodes: Iterable[EpisodeRef],
    counted: Literal["missing", "arrived"] = "missing",
    replacing: Iterable[EpisodeRef] = (),
) -> None:
    """Say which season all of *episodes* are in, or how many of each are *counted* so, and the
    one episode. A season with none but those a copy is *replacing* says how many of these."""
    wanted, there = set(episodes), set(replacing)
    seasons = sorted({e.season for e in wanted})
    if len(seasons) == 1:
        item["season"] = seasons[0]
    elif seasons:
        item["seasons"] = []
        for n in seasons:
            of = {e for e in wanted if e.season == n}
            lacked = len(of - there)
            count: dict[str, int] = {counted: lacked} if lacked else {"replacing": len(of)}
            item["seasons"].append({"n": n, **count})
    if len(wanted) == 1:
        item["episode"] = next(iter(wanted)).number


def _item(
    key: str,
    kind: Kind,
    title: str,
    parts: Sequence[Part],
    *,
    better: bool = False,
) -> Item:
    """The row of a title whose downloads, searches and awaited episodes are *parts*."""
    # Imported here: what that module reads imports this one.
    from mediaman.domain.downloads.waiting import wait_of

    state = most_telling(p.state for p in parts)
    can = _can(state, parts)
    # What waits for room to take the place of what plays goes on by itself.
    held_up = [p for p in parts if p.stuck]
    by_itself = bool(held_up) and all(p.stuck == "room" and p.replaces for p in held_up)
    if by_itself:
        parts = [replace(p, state="waiting_for_space", stuck=None) if p.stuck else p for p in parts]
        state = most_telling(p.state for p in parts)
    lead = [p for p in parts if p.state == state]
    first = min(lead, key=_lands)
    stuck = sorted((p for p in parts if p.stuck), key=lambda p: _STUCK.index(p.stuck or "other"))
    # A copy found for a file that is there is another copy of it, whoever wanted it.
    another = (
        by_itself
        or all(p.another for p in lead)
        or ((state == "waiting_for_space" or state in _SEARCHED) and all(p.replaces for p in lead))
    )
    told = next((p.told for p in lead if p.told not in ("", IN_LINE)), "")
    # Said only where nothing of the title is on its way but what is in line.
    if state == "queued" and all(p.told == IN_LINE or p.state == "coming" for p in parts):
        told = IN_LINE
    if any(p.told == "another" and p.looking for p in parts):
        told = "another"
    elif told == "another" and state in _SEARCHED:
        told = ""  # said only while a search for it runs or a person waits for one
    group: Group = "way"
    if better:
        group = "back"
    elif stuck:
        group = "way"  # whatever is looked for or still to come beside it
    elif state == "coming":
        group = "coming"
    # By the searches made, so that one that starts by itself does not move the row.
    elif state in _SEARCHED and told != "another" and not all(p.another for p in lead):
        group = "looking" if any(p.searched for p in parts) else "way"
    item = _blank(key, kind, title, group, state)
    item["wait"] = wait_of(parts)
    # One is put in its place while others wait for theirs: more of it is to come.
    if item["wait"] == "downloading" and state == "almost_ready":
        item["state"] = "downloading"
    item["percent"], item["minutes"] = first.percent, first.minutes
    _numbers(
        item,
        (e for p in parts for e in p.episodes),
        replacing=(e for p in parts for e in p.here),
    )
    item["can"] = can
    if first.size:
        item["size"] = first.size
    if stuck:
        worst = stuck[0]
        item["stuck"], item["why"] = worst.stuck or "other", _why(worst)
        told = worst.told or told
        if worst.room:
            item["room"] = worst.room
        if worst.state != state:
            item["part"] = _part_name(worst.episodes)
    elif state == "waiting_for_space" and first.room:
        item["room"] = first.room
    # Where something is stuck, the row speaks for that.
    spoken = stuck[:1] or lead
    if asks := next((p.asks for p in spoken if p.asks), None):
        item["asks"] = asdict(asks)
    if state == "waiting_for_space" and any(is_making(p.room or {}) for p in lead):
        item["making"] = True
    if state in _SEARCHED:
        item["looking"] = any(p.looking for p in parts)
        item["sought"] = all(p.sought for p in lead)
        # Never searched for yet, and no search of it runs: it waits for its turn.
        if not (item["looking"] or told) and group == "way":
            told = "turn"
        if since := min((p.since for p in parts if p.since), default=None):
            item["since"] = since.isoformat()
        if soonest := min((p.next_look for p in lead if p.next_look), default=None):
            item["next_look"] = soonest.isoformat()
        if last := max((p.last_look for p in lead if p.last_look), default=None):
            item["last_look"] = last.isoformat()
    if told:
        item["told"] = told
    if better:
        item["copy"] = "better"
    elif another:
        item["copy"] = "another"
    if first.day:
        item["day"] = first.day.isoformat()
    return item


def _landed_of(parts: Sequence[Part], events: Sequence[Event]) -> dict[EpisodeRef, int]:
    """As 100 each, what of *events* is of the wait that *parts* are: of each season that still
    has some to come, what landed of it in one go with that."""
    far: dict[EpisodeRef, int] = {}
    newest = sorted(events, key=lambda e: e.at, reverse=True)
    for season in {e.season for p in parts for e in p.episodes}:
        mine = [p for p in parts if any(e.season == season for e in p.episodes)]
        # One found long after the rest landed was looked for all the while: it is of the same
        # go. What else is still looked for says so of itself alone, so only where nothing
        # downloads.
        start = min(
            (
                p.added if p.wanted is None or p.replaces else min(p.added, p.wanted)
                for p in [p for p in mine if p.download is not None] or mine
            ),
            default=0.0,
        )
        for event in newest:
            if not (landed := [e for e in event.episodes if e.season == season]):
                continue
            if event.at.timestamp() < start - _ONE_GO.total_seconds():
                break
            start = min(start, event.at.timestamp())
            far |= dict.fromkeys(landed, 100)
    return far


def _tell_all(
    item: Item,
    parts: Sequence[Part],
    events: Sequence[Event],
    outage: str,
) -> None:
    """Tell the *item* of a show, or of a season of it, of all that comes of it: the one figure of
    how far it is that every page gives. It is of what is waited for: the seasons that still have
    some to come, and of each only the episodes that had to. What of those has landed (*events*)
    counts as here, and what is still looked for, for however long, as not begun: it starts
    at nothing once it is found. By the first to land alone it would start over at each one."""
    downloads = [p for p in parts if p.download is not None]
    sought = [p for p in parts if p.search is not None and p.state != "coming"]
    # A copy of what is here is a go of its own: beside what is missing it is not what is waited
    # for, and alone nothing that landed or is looked for is of it.
    counted = downloads
    if downloads and all(p.replaces for p in downloads):
        events, sought = (), []
    else:
        counted = [p for p in downloads if not p.replaces]
    far = _landed_of([*counted, *sought], events)
    if not far and (not downloads or len(downloads) + len(sought) == 1):
        return
    unfound = {e: 0 for p in sought for e in p.episodes if e not in far}
    far |= unfound
    far |= {e: p.percent or 0 for p in counted for e in p.episodes}
    if not far:
        return
    # Not all of it, whatever is in, while any of it is looked for.
    item["percent"] = min(sum(far.values()) // len(far), 99 if sought else 100)
    if not downloads:
        return
    item["coming"] = len({e for p in downloads if not p.stuck for e in p.episodes})
    item.pop("size", None)
    going = [p.download for p in downloads if p.state in ("downloading", "queued") and p.download]
    # One is put in its place while others wait for theirs: more of it is to come.
    if item["state"] == "almost_ready" and any(p.state == "queued" for p in downloads):
        item["state"] = "downloading"
        item["minutes"] = None
    speed = sum(q.bytes_per_second for q in going)
    # What stands still, or is yet to be found, has no time; nor then has all of it.
    timed = not unfound and all(
        p.state in ("downloading", "queued", "almost_ready") for p in downloads
    )
    seconds = seconds_to_fetch(sum(max(q.remaining_bytes, 0) for q in going), speed)
    item["left"] = whole_minutes(seconds) if timed and seconds is not None and not outage else None


def _row(
    media: TitleKey,
    title: str,
    parts: Sequence[Part],
    events: Sequence[Event] = (),
    *,
    better: bool = False,
    outage: str = "",
    landed: Sequence[Event] | None = None,
) -> Row:
    """The row of a title of *parts*. What has *landed* of it is given for the whole of a title: a
    season alone is told by what of it lands first."""
    key = f"{media.kind}-{media.tmdb_id}" + (":better" if better else "")
    kind: Kind = "film" if media.kind == "movie" else "show"
    item = _item(key, kind, title, parts, better=better)
    if kind == "show" and landed is not None:
        _tell_all(item, parts, landed, outage)
    return Row(
        item,
        media,
        downloads=tuple(p.download for p in parts if p.download),
        searches=tuple(p.search for p in parts if p.search),
        parts=tuple(parts),
        arrived=frozenset(e for event in events for e in event.episodes),
        arrived_at=max((event.at for event in events), default=None),
        landed=tuple(landed or ()),
    )


def _arrival_row(media: TitleKey, title: str, events: Sequence[Event]) -> Row:
    """The row of a title nothing of which is on its way, for what arrived of it."""
    kind: Kind = "film" if media.kind == "movie" else "show"
    item = _blank(f"{media.kind}-{media.tmdb_id}", kind, title, "ready", "ready")
    episodes = frozenset(e for event in events for e in event.episodes)
    at = max(event.at for event in events)
    _numbers(item, episodes, "arrived")
    item["percent"], item["at"] = 100, at.isoformat()
    return Row(item, media, arrived=episodes, arrived_at=at)


#: What is told of a title that is here, but whose files Plex has under another.
MISFILED = "misfiled"


def _place(row: Row, item: Item) -> tuple[int, int, float, float, str]:
    """Where a row stands among those told: the newest arrival first, what moves by the minutes left, what is looked for with what was
    given up on last, what comes by its day, the rest by name."""
    group = item["group"]
    rank, when, then = 0, 0.0, min((p.added for p in row.parts), default=0.0)
    if group == "ready":
        when = -_epoch(row.arrived_at)
    elif group == "way":
        rank = _WAY.index(item["state"])
        minutes = _all_in(item)
        when = float("inf") if minutes is None else float(minutes)
    elif group == "looking":
        rank, when = int(item["state"] == "given_up"), then
    elif group == "coming":
        when = float(date.fromisoformat(item["day"]).toordinal()) if "day" in item else 0.0
    return _GROUPS.index(group), rank, when, then, item["title"].casefold()


def _ordered(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda row: _place(row, row.item))


def gather(
    response: DownloadsResponse,
    tried: Sequence[tuple[TitleKey, str, str]],
    *,
    arrived: Sequence[Event] = (),
    room: Mapping[str, tuple[bool, dict[str, object]]] | None = None,
    outage: str = "",
    costs_none: Collection[str] = (),
    replacing: Collection[str] = (),
    server_down: bool = False,
    setting_up: bool = False,
    there: Mapping[TitleKey, Collection[EpisodeRef]] | None = None,
    landed: Sequence[Event] | None = None,
    betters: Collection[str] = (),
    wanted: Mapping[str, float] | None = None,
    marked: Mapping[TitleKey, Collection[EpisodeRef]] | None = None,
    not_out: Mapping[TitleKey, date | None] | None = None,
    stalled: Collection[str] = (),
) -> list[Row]:
    """A row a title of *response*, the queue's cards, of the *tried*
    replacements (title, name and how the try stands) and of what
    *arrived*, in the list's order. *room* says, by ref, of each download or search short of room
    whether room is on its way, and what it needs, and *costs_none* which of the searches no title
    goes for, *replacing* the searches short of room for what is there already. *server_down*: NZBGet gets
    nothing from its news server; *setting_up*: it is still to be told of a new disk. *there* holds the episodes that are there of the shows that
    download, and *landed* what came of them, longer ago too: without it, what *arrived*. *betters*
    are the refs of those among these that were better copies nobody asked for. *wanted* says, by
    ref, since when a download or search has been looked for, and *marked* by show which of its
    episodes are looked for though they are there, as their files are being replaced.
    *not_out* holds the films searched for that cannot be watched at home yet, with the day they
    can where that is known: such a film comes, and is not looked for. *stalled* are the refs of
    the downloads whose library disk is away."""
    room, there, wanted, marked = room or {}, there or {}, wanted or {}, marked or {}
    not_out = not_out or {}
    goes_on = goes_on_at(response.get("stops", ()))
    # What a find that could not be sent waits for, where that is known.
    unsent = _HELD_UP if server_down else _SETTING_UP if setting_up else ""
    main: defaultdict[TitleKey, list[Part]] = defaultdict(list)
    better: defaultdict[TitleKey, list[Part]] = defaultdict(list)
    names: dict[TitleKey, str] = {}

    # By the plain name: years are told apart once, over every row (_labelled).
    def name(media: TitleKey, card: Mapping[str, object]) -> None:
        names[media] = str(card["title"])

    hero = response["hero"]
    for card in [*([hero] if hero else []), *response["queue"]]:
        for q in cast("tuple[QueueItem, ...]", card.get("q", ())):
            if q.status is QueueStatus.SEARCHING:
                part = _search_part(
                    q,
                    room,
                    unsent=unsent,
                    costs_none=q.ref in costs_none,
                    replaces=q.ref in replacing,
                    there=marked.get(q.key, ()),
                    goes_on=goes_on,
                )
                if q.key in not_out and not (part.replaces or part.told == "another"):
                    day = not_out[q.key]
                    part = Part(state="coming", added=part.added, day=day, search=q)
                main[q.key].append(replace(part, wanted=wanted.get(q.ref)))
            else:
                # A better copy nobody asked for is no news of the title: it has its own row.
                unasked = q.replaces_existing and not q.asked
                # One that still downloads goes on without the disk.
                if q.ref in stalled and q.status in _STANDS:
                    q = replace(
                        q,
                        status=QueueStatus.NEEDS_ATTENTION,
                        attention=_NO_DISK,
                        disk_away=True,
                    )
                part = _download_part(
                    q, room, outage, server_down=server_down, there=there.get(q.key, ())
                )
                (better if unasked else main)[q.key].append(replace(part, wanted=wanted.get(q.ref)))
            name(q.key, card)
    for card in response["upcoming"]:
        entry = cast("Any", card["entry"])
        episodes = (entry.episode,) if entry.episode else ()
        main[entry.key].append(Part(state="coming", episodes=episodes, day=entry.date))
        name(entry.key, card)
    for media, title, said in tried:
        names.setdefault(media, title)
        if media in main or media in better:
            continue
        if said == "looking":
            main[media].append(Part(state="searching", another=True, told="another", looking=True))
        elif unsent and said == _NOT_SENT:
            main[media].append(Part(state="searching", another=True, told=unsent))

    came: defaultdict[TitleKey, list[Event]] = defaultdict(list)
    for event in arrived:
        came[event.key].append(event)
        names.setdefault(event.key, event.title)
    # A better copy nobody asked for is a go of its own, as what else came is.
    of_go: defaultdict[tuple[TitleKey, bool], list[Event]] = defaultdict(list)
    for event in arrived if landed is None else landed:
        if event.key in main or event.key in better:
            of_go[event.key, event.ref in betters].append(event)
    rows = [
        _row(
            media,
            names[media],
            parts,
            came.get(media, ()),
            outage=outage,
            landed=of_go.get((media, False), ()),
        )
        for media, parts in main.items()
    ]
    rows += [
        _row(
            media,
            names[media],
            parts,
            better=True,
            outage=outage,
            landed=of_go.get((media, True), ()),
        )
        for media, parts in better.items()
    ]
    rows += [
        _arrival_row(media, names[media], events)
        for media, events in came.items()
        if media not in main
    ]
    return _ordered(rows)


# --- what the library knows of each row --------------------------------------------------------


def _episode_keys(
    conn: sqlite3.Connection, shows: Sequence[str]
) -> dict[tuple[str, int], dict[int, str]]:
    """By show rating key and season, the rating key Plex gives each episode number."""
    found: defaultdict[tuple[str, int], dict[int, str]] = defaultdict(dict)
    if shows:
        # rationale: only "?" placeholders are interpolated; every value is bound
        rows = conn.execute(
            "SELECT show_rating_key, season_number, episode_keys FROM media_items"  # nosec B608
            f" WHERE show_rating_key IN ({','.join('?' * len(shows))})",
            list(shows),
        )
        for show, season, raw in rows:
            for episode in json.loads(raw) if raw else []:
                if episode.get("number") is not None and episode.get("key"):
                    found[show, season][episode["number"]] = str(episode["key"])
    return dict(found)


def _season_of(row: Row) -> int | None:
    """The season whose episodes a show's row tells: that of the download that lands first,
    else of what arrived last; None for one only searched for or awaited."""
    moving = [p for p in row.parts if p.download is not None and p.episodes]
    if moving:
        return min(moving, key=_lands).episodes[0].season
    return max((e.season for e in row.arrived), default=None)


def _episodes(
    states: Sequence[EpisodeState], row: Row, keys: Mapping[int, str], season: int, today: date
) -> list[Episode]:
    """The episodes of *season* that are there, coming, or should be there by now."""
    from mediaman.web.routes.watch.pages import play_href

    coming = {
        e.number
        for p in row.parts
        # A download that waits for a person brings nothing yet.
        if p.download is not None and p.stuck not in ("other", "room", "disk")
        for e in p.episodes
        if e.season == season
    }
    found: list[Episode] = []
    for episode in states:
        if episode.episode.season != season:
            continue
        n = episode.episode.number
        due = episode.wanted and episode.air_date is not None and episode.air_date <= today
        if not (episode.has_file or due or n in coming):
            continue
        key = keys.get(n) if episode.has_file else None
        state: Literal["ready", "moving", "waits"] = (
            "ready" if key else "moving" if episode.has_file or n in coming else "waits"
        )
        play = play_href(key, resume=True) if key else None
        found.append({"n": n, "name": episode.title, "state": state, "play": play})
    return found


def _hold_posters(conn: sqlite3.Connection, secret_key: str, titles: Iterable[TitleKey]) -> None:
    """Has TMDB asked for the details of the titles the library lacks of which none are held,
    for their posters: the engine keeps no pictures. What it answered, or that it did not, is
    held, so no title is asked about at each build."""
    from mediaman.web.routes.downloads_strip import held_poster

    wanted = [
        {"media_type": t.kind, "id": t.tmdb_id}
        for t in titles
        if not held_poster(t.kind, t.tmdb_id)
    ]
    if not wanted:
        return
    client = TmdbClient.from_db(conn, secret_key, timeout=_TMDB_TIMEOUT_S, retry=False)
    if client is not None:
        catalog.hold_posters(client, wanted)


def _dress(
    conn: sqlite3.Connection,
    secret_key: str,
    engine: Engine,
    rows: Sequence[Row],
    today: date,
    *,
    ask_posters: bool,
) -> list[Row]:
    """*rows* with the address and poster of each title, the episodes of a show and what of it
    plays; a title that arrived and that Plex does not list yet is almost ready, not ready, and one
    whose files Plex has under another title waits for an admin to put that right.
    Without *ask_posters* a poster not held is left out, and TMDB is not waited for."""
    from mediaman.web.routes.downloads_strip import (
        SMALL_DRAWN_WIDTH,
        held_poster,
        held_ref,
        held_told,
        library_of,
        sized_poster,
    )
    from mediaman.web.routes.poster.title_art import title_art

    titled = [(row, row.media) for row in rows if row.media is not None]
    if not titled:
        return list(rows)
    index = library_of(conn, secret_key)
    view = catalog.download_view()
    view.prime((media.kind, media.tmdb_id) for _, media in titled)
    refs = {
        media: held_ref(index, view, media.kind, media.tmdb_id, row.item["title"])
        for row, media in titled
    }
    if ask_posters:
        _hold_posters(conn, secret_key, [media for media, ref in refs.items() if ref is None])
    years = {m: state.year for m, state in engine.states(refs).items()}
    keys = _episode_keys(
        conn,
        [ref.partition("-")[2] for m, ref in refs.items() if ref and m.kind == "tv"],
    )

    misfiled: dict[tuple[str, int], str] = {}
    if any(row.is_arrival for row, _ in titled):
        # Imported where used: an app that starts with downloads off loads no engine code.
        from mediaman.domain.engine.library import plex_match

        misfiled = {(m.kind, m.tmdb_id): plex_match.told(m) for m in plex_match.mismatches(conn)}

    def dressed(row: Row) -> Row:
        media = row.media
        if media is None:
            return row
        item = cast(Item, dict(row.item))
        ref = refs[media]
        # The same year the row's cards name it by, so that both give it one address.
        year = years.get(media) or held_told(media.kind, media.tmdb_id).get("year")
        item["href"] = catalog.library_href(ref, item["title"], year=year) or title_path(
            f"tmdb-{media.kind}-{media.tmdb_id}", item["title"], year=year
        )
        own = ref.partition("-")[2] if ref else ""
        poster = title_art(own)["poster_url"] if own else held_poster(media.kind, media.tmdb_id)
        item["poster_url"] = sized_poster(poster, SMALL_DRAWN_WIDTH)
        plays: list[tuple[int, str]] = []
        states: tuple[EpisodeState, ...] = ()
        if media.kind == "tv":
            try:
                states = engine.episodes(media)
            except (EngineError, ValueError):
                states = ()
        if media.kind == "movie":
            plays = [(0, own)] if own else []
        elif (season := _season_of(row)) is not None:
            numbers = keys.get((own, season), {})
            listed = _episodes(states, row, numbers, season, today)
            ready = [e for e in listed if e["state"] == "ready"]
            # Of what only arrived, only what just came is offered to play.
            fresh = {e.number for e in row.arrived if e.season == season}
            plays = [(e["n"], numbers[e["n"]]) for e in ready if row.parts or e["n"] in fresh]
            if ready or item["episode"] is None:
                item["ready"], item["of"] = len(ready), len(listed)
            if len(listed) > 1:
                item["episodes"] = listed
        away: set[int] = set()
        if plays:
            # Imported where used, as above.
            from mediaman.domain.media_actions import lost

            # The reading the title's own page goes by. A film plays as episode 0.
            season = _season_of(row)
            away = {
                e.number if e else 0
                for e in lost.away(conn, media)
                if e is None or e.season == season
            }
        if row.is_arrival and not plays:
            item["state"], item["group"], item["arriving"] = "almost_ready", "way", True
            if wrong := misfiled.get((media.kind, media.tmdb_id)):
                item["state"], item["stuck"] = "needs_attention", "other"
                item["told"], item["why"], item["percent"] = MISFILED, wrong, None
        return replace(
            row,
            item=item,
            plays=tuple(plays),
            away=frozenset(away),
            year=year if isinstance(year, int) and year > 0 else None,
            listed=states,
            keys={season: found for (show, season), found in keys.items() if show == own},
        )

    # What Plex has not listed in the time it takes is no longer on its way: the title's own page
    # says why it does not play.
    now = now_utc()
    return [
        made
        for made in map(dressed, rows)
        if not (made.is_arrival and not made.plays and "stuck" not in made.item)
        or (made.arrived_at is not None and now - made.arrived_at <= LISTED_WITHIN)
    ]


def _labelled(conn: sqlite3.Connection, engine: Engine, rows: Sequence[Row]) -> list[Row]:
    """*rows* with a film named by its year too where another has its title."""

    def film_of(row: Row) -> int | None:
        media = row.media or (row.downloads[0].key if row.downloads else None)
        return media.tmdb_id if media is not None and media.kind == "movie" else None

    cards = [
        {"tmdb_id": tmdb_id, "media_type": "movie", "title": row.item["title"]}
        for row in rows
        if (tmdb_id := film_of(row)) is not None
    ]
    label_films(conn, engine, cast("Any", cards))
    labels = {c["tmdb_id"]: c["label"] for c in cards if "label" in c}
    return [
        replace(row, item=cast(Item, {**row.item, "title": labels[tmdb_id]}))
        if (tmdb_id := film_of(row)) in labels
        else row
        for row in rows
    ]


# --- the build everybody shares ----------------------------------------------------------------


def _outage(response: DownloadsResponse) -> str:
    said = response["outage"]
    if response["unreachable"]:
        return {DOWNLOADS_OFF: "off", STARTING: "starting"}.get(said, "engine")
    if CLIENT_PAUSED in said:
        return "paused"
    from mediaman.domain.engine import news_server

    if news_server.PROBLEM in said:
        return "news_server"
    if response.get("unfiled"):
        return "filing"
    # Whatever else the queue names keeps downloads from arriving: see its ``_HOLDING``.
    return "client" if said else ""


def _room_of(
    conn: sqlite3.Connection, engine: Engine, response: DownloadsResponse
) -> dict[str, tuple[bool, dict[str, object]]]:
    """By ref, of each download or search short of room, whether room is on its way, and what
    it needs."""
    space = Space(conn, engine)
    hero = response["hero"]
    found: dict[str, tuple[bool, dict[str, object]]] = {}
    for card in [*([hero] if hero else []), *response["queue"]]:
        for q in cast("tuple[QueueItem, ...]", card.get("q", ())):
            if q.status is QueueStatus.SEARCHING:
                if q.attention != NO_ROOM:
                    continue
                probe: Any = {"state": "needs_attention", "attention": NO_ROOM, "title": q.title}
                space.mark(probe, q.key, [q.ref])
                waiting = bool(probe.get("space"))
            elif card.get("space") or card.get("held_for_room"):
                waiting = bool(card.get("space"))
            else:
                continue
            size = q.size_bytes if q.unfetched or q.status is QueueStatus.SEARCHING else 0
            found[q.ref] = (waiting, space.room(q.key, q.ref, size))
    return found


def _short(response: DownloadsResponse) -> list[QueueItem]:
    """The searches short of room."""
    hero = response["hero"]
    return [
        q
        for card in [*([hero] if hero else []), *response["queue"]]
        for q in cast("tuple[QueueItem, ...]", card.get("q", ()))
        if q.status is QueueStatus.SEARCHING and q.attention == NO_ROOM
    ]


def _replacing(engine: Engine, short: Sequence[QueueItem]) -> set[str]:
    """Those of *short* for what is there already: the film, or every episode of the season that
    is out."""
    states = engine.states({q.key for q in short}) if short else {}

    def there(q: QueueItem) -> bool:
        if (state := states.get(q.key)) is None:
            return False
        if q.key.kind == "movie":
            return state.status is TitleStatus.IN_LIBRARY
        full = {s.number for s in state.seasons if 0 < s.aired <= s.with_file}
        return all(e.season in full for e in q.episodes)

    return {q.ref for q in short if there(q)}


def _costs_none(engine: Engine, short: Sequence[QueueItem]) -> set[str]:
    """Those of *short* whose find is none of the engine's wishes, as where a file is there that
    is to be replaced: no title goes for it."""
    wished = {landing.key for landing, _ in engine.wishes()} if short else set()
    return {q.ref for q in short if q.key not in wished}


def _there(engine: Engine, response: DownloadsResponse) -> dict[TitleKey, set[EpisodeRef]]:
    """By show, the episodes that are there of those whose downloads were not to replace any: a
    file may have come by another way since."""
    hero = response["hero"]
    shows = {
        q.key
        for card in [*([hero] if hero else []), *response["queue"]]
        for q in cast("tuple[QueueItem, ...]", card.get("q", ()))
        if q.key.kind == "tv"
        and not q.replaces_existing
        and q.status not in (QueueStatus.SEARCHING, QueueStatus.IMPORTING)
    }
    found = {}
    for show in shows:
        try:
            found[show] = {e.episode for e in engine.episodes(show) if e.has_file}
        except (UnknownTitle, ValueError):
            continue  # dropped since the queue was read
    return found


def _marked(conn: sqlite3.Connection) -> dict[TitleKey, set[EpisodeRef]]:
    """By show, the episodes whose file a person wants replaced: the engine looks for them as if
    none were there, though they play meanwhile."""
    from mediaman.domain.engine.library.namesakes import NOT_THERE_SQL

    found: defaultdict[TitleKey, set[EpisodeRef]] = defaultdict(set)
    for tmdb_id, season, number in conn.execute(
        "SELECT s.tmdb_id, e.season_number, e.episode_number FROM engine_episode_files f"  # nosec B608
        " JOIN engine_series s ON s.id = f.series_id"
        " JOIN engine_episodes e ON e.series_id = f.series_id AND e.file_id = f.id"
        f" WHERE f.id IN ({NOT_THERE_SQL})"
    ):
        found[TitleKey("tv", tmdb_id)].add(EpisodeRef(season, number))
    return found


def _wanted(
    conn: sqlite3.Connection, response: DownloadsResponse, landed: Sequence[Event]
) -> dict[str, float]:
    """By ref, since when what each download or search of a show is for has been looked for, where
    something of the show has *landed*: since the first search of its season that can have been
    for that very episode, one after it aired, last landed or was last deleted. None of what is
    to take the place of a file."""
    hero = response["hero"]
    came = {event.key for event in landed if event.key.kind == "tv"}
    queue = [
        q
        for card in [*([hero] if hero else []), *response["queue"]]
        for q in cast("tuple[QueueItem, ...]", card.get("q", ()))
        if q.key in came and not q.replaces_existing
    ]
    shows = {q.key for q in queue}
    if not shows:
        return {}
    from mediaman.domain.engine.decide import planner

    ids = [show.tmdb_id for show in shows]
    marks = ",".join("?" * len(ids))
    searched: defaultdict[tuple[int, int | None], list[str]] = defaultdict(list)
    # rationale: only "?" placeholders are interpolated, in each of these; every value is bound
    for tmdb_id, season, at in conn.execute(
        "SELECT s.tmdb_id, j.season_number, j.created_at FROM engine_search_jobs j"  # nosec B608
        " JOIN engine_series s ON s.id = j.title_id"
        f" WHERE j.kind = 'tv' AND j.reason != 'cutoff' AND s.tmdb_id IN ({marks})"
        " ORDER BY j.created_at",
        ids,
    ):
        searched[tmdb_id, season].append(at)
    # What a search has to come after to have been for an episode: it is out, and last landed.
    after: dict[tuple[int, int, int | None], str] = {}
    for tmdb_id, season, number, air, at in conn.execute(
        "SELECT s.tmdb_id, e.season_number, e.episode_number, e.air_date_utc,"  # nosec B608
        " MAX(CASE WHEN g.state = 'imported' THEN g.state_since END)"
        " FROM engine_series s JOIN engine_episodes e ON e.series_id = s.id"
        " LEFT JOIN engine_grab_items i ON i.episode_id = e.id"
        " LEFT JOIN engine_grabs g ON g.id = i.grab_id"
        f" WHERE s.tmdb_id IN ({marks}) GROUP BY e.id",
        ids,
    ):
        out = planner.may_air_at(air)
        after[tmdb_id, season, number] = max(out.isoformat() if out else "", at or "")
    for tmdb_id, season, at in conn.execute(
        "SELECT d.tmdb_id, d.season_number, MAX(a.created_at) FROM deleted_media d"  # nosec B608
        " JOIN audit_log a ON a.id = d.audit_id"
        f" WHERE d.media_type != 'movie' AND d.tmdb_id IN ({marks}) GROUP BY 1, 2",
        ids,
    ):
        if season is not None and (deleted := parse_iso_utc(at)):
            after[tmdb_id, season, None] = deleted.isoformat()

    def since(show: TitleKey, e: EpisodeRef) -> str | None:
        """When *e* was first looked for, as stored: such times sort as they are written."""
        bound = max(after.get((show.tmdb_id, e.season, n), "") for n in (e.number, None))
        firsts = []
        for season in (e.season, None):  # a search for all of the show has none
            times = searched[show.tmdb_id, season]
            firsts += times[bisect_left(times, bound) :][:1]
        return min(firsts, default=None)

    found: dict[str, float] = {}
    for q in queue:
        if times := [at for e in q.episodes if (at := since(q.key, e))]:
            found[q.ref] = _epoch(parse_iso_utc(min(times)))
    return found


def _still_there(engine: Engine, arrived: Sequence[Event]) -> list[Event]:
    """Those of *arrived* whose files the engine still has: what was deleted since is not there
    to watch."""
    states = engine.states({event.key for event in arrived})
    there = []
    for event in arrived:
        if (state := states.get(event.key)) is None:
            continue
        if event.key.kind == "movie":
            if state.status is TitleStatus.IN_LIBRARY:
                there.append(event)
            continue
        held = {season.number for season in state.seasons if season.with_file}
        if episodes := tuple(e for e in event.episodes if e.season in held):
            there.append(replace(event, episodes=episodes))
    return there


def _unasked(conn: sqlite3.Connection, since: datetime) -> set[str]:
    """The refs of the better copies nobody asked for that landed *since*."""
    rows = conn.execute(
        "SELECT tracking_id FROM engine_grabs WHERE state = 'imported' AND origin = 'upgrade'"
        " AND asked = 0 AND state_since >= ?",
        (since.isoformat(),),
    )
    return {ref for (ref,) in rows}


def _tried(conn: sqlite3.Connection, now: datetime) -> list[tuple[TitleKey, str, str]]:
    """Each title whose replacement a person lately asked another copy of, with its name and
    how that stands: "looking", or how its search ended."""
    if engine_mode() != "on":
        return []
    from mediaman.domain.engine import state
    from mediaman.domain.engine.decide import search_state

    found = []
    for r in state.replacements_asked_again(conn, (now - _TRIED_FOR).isoformat()):
        said = search_state.other_copy(conn, r["kind"], r["tmdb_id"]) or ""
        found.append((TitleKey(r["kind"], r["tmdb_id"]), r["title"], said))
    return found


def _not_out(
    engine: Engine, response: DownloadsResponse, today: date
) -> dict[TitleKey, date | None]:
    """The films searched for that are not out to watch at home, with the day they are where
    that is known. Judged as the mail of what was not found judges it."""
    hero = response["hero"]
    searched = [
        q
        for card in [*([hero] if hero else []), *response["queue"]]
        for q in cast("tuple[QueueItem, ...]", card.get("q", ()))
        if q.status is QueueStatus.SEARCHING and q.key.kind == "movie"
    ]
    if not searched:
        return {}
    films = [key for key in not_out_yet(engine, searched, today) if key.kind == "movie"]
    titles = engine.titles_for([("movie", key.tmdb_id, None, None) for key in films])
    return {
        key: title.release_date if title else None for key, title in zip(films, titles, strict=True)
    }


def _indexers(conn: sqlite3.Connection, rows: Sequence[Row]) -> dict[str, Indexer]:
    refs = [q.ref for row in rows for q in row.downloads]
    if not refs:
        return {}
    marks = ",".join("?" * len(refs))
    # rationale: only "?" placeholders are interpolated; every value is bound
    found = conn.execute(
        "SELECT g.tracking_id, i.id, i.name FROM engine_grabs g"  # nosec B608
        f" JOIN engine_indexers i ON i.id = g.indexer_id WHERE g.tracking_id IN ({marks})",
        refs,
    )
    return {ref: {"id": number, "name": name} for ref, number, name in found}


def _failures(conn: sqlite3.Connection, rows: Sequence[Row]) -> dict[str, str]:
    """By search ref, why the last download of what a failed search is for failed."""
    failed = [p.search for row in rows for p in row.parts if p.search and p.told == "failed"]
    if not failed:
        return {}
    # Imported where used: with downloads off no engine code is loaded.
    from mediaman.domain.engine.reasons import plain_reason

    found: dict[str, str] = {}
    for q in failed:
        table = "engine_movies" if q.key.kind == "movie" else "engine_series"
        seasons = sorted({e.season for e in q.episodes})
        marks = ",".join("?" * len(seasons))
        of_season = (
            " AND EXISTS (SELECT 1 FROM engine_grab_items i JOIN engine_episodes e"
            f" ON e.id = i.episode_id WHERE i.grab_id = g.id AND e.season_number IN ({marks}))"
        )
        # rationale: a fixed table name and "?" placeholders alone are interpolated
        row = conn.execute(
            f"SELECT g.last_error FROM engine_grabs g JOIN {table} t ON t.id = g.title_id"  # nosec B608
            " WHERE g.kind = ? AND t.tmdb_id = ? AND g.state = 'failed'"
            f"{of_season if seasons else ''} ORDER BY g.state_since DESC, g.id DESC LIMIT 1",
            (q.key.kind, q.key.tmdb_id, *seasons),
        ).fetchone()
        if row and row[0]:
            found[q.ref] = _why(Part(state="searching", why=plain_reason(row[0])))
    return found


def _limited(conn: sqlite3.Connection, engine: Engine, rows: Sequence[Row]) -> frozenset[str]:
    """The keys of the *rows* that wait for room which a disk's daily limit holds back."""
    space = Space(conn, engine)
    found = set()
    for row in rows:
        short = any(p.state == "waiting_for_space" or p.stuck == "room" for p in row.parts)
        if short and space.limit_holds(row.media):
            found.add(row.item["key"])
    return frozenset(found)


def _stalled(conn: sqlite3.Connection, response: DownloadsResponse) -> set[str]:
    # Imported here, as that module reads this one.
    from mediaman.domain.media_actions import lost

    hero = response["hero"]
    cards = [*([hero] if hero else []), *response["queue"]]
    waiting = {
        q.key
        for card in cards
        for q in cast("tuple[QueueItem, ...]", card.get("q", ()))
        if q.status in _STANDS
    }
    return lost.stalled_downloads(conn, waiting)


def _gathered(conn: sqlite3.Connection) -> Built:
    """The list before what only draws it is read: its rows have no address or poster, and one
    that arrived is not told from one Plex lists."""
    response = build_downloads_response(conn)
    outage = _outage(response)
    if response["unreachable"]:
        return Built(response, outage=outage)
    now = now_utc()
    from mediaman.domain.engine import news_server
    from mediaman.domain.engine.library import places

    try:
        engine = current.engine()
        landed = engine.events(kinds={EventKind.IMPORTED}, since=now - _LANDED_FOR)
        arrived = [event for event in landed if event.at >= now - READY_FOR]
        short = _short(response)
        rows = gather(
            response,
            _tried(conn, now),
            arrived=_still_there(engine, arrived),
            room=_room_of(conn, engine, response),
            outage=outage,
            costs_none=_costs_none(engine, short),
            replacing=_replacing(engine, short),
            server_down=bool(news_server.problems(conn)),
            setting_up=places.nzbget_waits(conn, now),
            there=_there(engine, response),
            landed=landed,
            betters=_unasked(conn, now - _LANDED_FOR),
            wanted=_wanted(conn, response, landed),
            marked=_marked(conn),
            not_out=_not_out(engine, response, now.date()),
            stalled=_stalled(conn, response),
        )
        _date(conn, rows)
        limited = _limited(conn, engine, rows)
    except EngineError:
        return Built(response, outage="engine")
    return Built(
        response,
        tuple(rows),
        outage,
        indexers=_indexers(conn, rows),
        failures=_failures(conn, rows),
        limited=limited,
    )


def _date(conn: sqlite3.Connection, rows: Iterable[Row]) -> None:
    """Say on each item of *rows* that waits for a day when that is, in words."""
    # Imported here: it draws its cards from this module, and the engine is loaded only where on.
    from mediaman.domain.downloads.card_words import date_words
    from mediaman.domain.engine.metadata.refresh import home_dated_films

    home = home_dated_films(conn)
    for row in rows:
        if row.media and (coming := [p for p in row.parts if p.state == "coming"]):
            day = min((p.day for p in coming if p.day), default=None)
            at_home = row.media.tmdb_id in home
            row.item["comes"] = date_words(row.media.kind, day, at_home=at_home)


def _build(conn: sqlite3.Connection, secret_key: str, *, ask_posters: bool = True) -> Built:
    found = _gathered(conn)
    if not found.rows:
        return found
    today = now_utc().date()
    try:
        engine = current.engine()
        rows = _dress(conn, secret_key, engine, found.rows, today, ask_posters=ask_posters)
        return replace(found, rows=tuple(_labelled(conn, engine, rows)))
    except EngineError:
        return Built(found.response, outage="engine")


_lock = threading.Lock()
# One build at a time: what else asks meanwhile takes what it makes.
_build_lock = threading.Lock()
_generation = 0
_held: tuple[float, int, Built] | None = None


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


def _fresh() -> Built | None:
    held = _held
    if held is None or held[1] != built_generation() or time.monotonic() - held[0] >= HOLD_S:
        return None
    return held[2]


def built(conn: sqlite3.Connection, secret_key: str) -> Built:
    """The list as built within the last few seconds, for every caller, else built anew: at
    most one build in that time, however many screens ask."""
    global _held
    if found := _fresh():
        return found
    with _build_lock:
        if found := _fresh():
            return found
        started, generation = time.monotonic(), built_generation()
        made = _build(conn, secret_key)
        _held = (started, generation, made)
        return made


def reset() -> None:
    """Drop the held build."""
    global _held
    _held = None


# --- what one person is told -------------------------------------------------------------------

_Asked = Mapping[tuple[str, int], Sequence[tuple[str, datetime, datetime | None]]]


def _asked(conn: sqlite3.Connection) -> _Asked:
    """Who asked for each title, by its kind and TMDB id: each name, when, and when it was
    done, None while it is open."""
    found: defaultdict[tuple[str, int], list[tuple[str, datetime, datetime | None]]] = defaultdict(
        list
    )
    for kind, tmdb_id, username, at, done in conn.execute(
        "SELECT r.media_type, r.tmdb_id, u.username, r.requested_at, r.done_at"
        " FROM user_download_requests r JOIN admin_users u ON u.id = r.user_id"
        " ORDER BY r.requested_at, r.id"
    ):
        if requested := parse_iso_utc(at):
            found[kind, tmdb_id].append((username, requested, parse_iso_utc(done)))
    return found


def _watched(
    conn: sqlite3.Connection, username: str, keys: Sequence[str]
) -> tuple[set[str], set[str]]:
    """Which of the rating keys *keys* *username* has begun, and which watched."""
    begun: set[str] = set()
    watched: set[str] = set()
    if not keys:
        return begun, watched
    marks = ",".join("?" * len(keys))
    # rationale: only "?" placeholders are interpolated; every value is bound
    for key, done, position in conn.execute(
        "SELECT rating_key, watched OR seen_at IS NOT NULL, position_s FROM watch_progress"  # nosec B608
        f" WHERE username = ? AND rating_key IN ({marks})",
        (username, *keys),
    ):
        if done:
            watched.add(key)
        if done or position > 0:
            begun.add(key)
    played = {
        r[0]
        for r in conn.execute(
            f"SELECT rating_key FROM plex_plays WHERE username = ? AND rating_key IN ({marks})",  # nosec B608
            (username, *keys),
        )
    }
    return begun | played, watched | played


def _names(row: Row, asked: _Asked) -> list[str]:
    """Who the row's title is asked for by: of one that only arrived, who had asked when it
    came."""
    if row.media is None:
        return []
    spans = asked.get((row.media.kind, row.media.tmdb_id), ())
    came = row.arrived_at
    if row.is_arrival and came is not None:
        names = [n for n, at, done in spans if at <= came and (done is None or came <= done)]
    else:
        names = [n for n, _, done in spans if done is None]
    return list(dict.fromkeys(names))


def _asked_by_mail(
    row: Row, names: Sequence[str], username: str, mailed: Mapping[str, bool]
) -> list[str]:
    """*names* with *username* too where their ask of the row's title is held only as a mail
    notice, by what `list_keys` says of them."""
    anyway = mailed.get(row.item["key"])
    if anyway or (anyway is False and row.item["group"] == "coming"):
        return [*names, username]
    return list(names)


def _tell(
    row: Row, names: Sequence[str], username: str | None, watched: set[str], *, admin: bool
) -> Item:
    """*row* as *username* is told it."""
    mine = username in names
    item = row.item
    readable = [(n, key) for n, key in row.plays if n not in row.away]
    play = next((key for _, key in readable if key not in watched), None)
    if row.media is not None and row.media.kind == "movie" and readable:
        play = readable[0][1]
    if play:
        from mediaman.web.routes.watch.pages import play_href

        play = play_href(play, resume=True)
    if admin:
        told = cast(Item, {**item, "mine": mine, "play": play})
        if others := [n for n in names if n != username]:
            told["who"] = others
        return told
    seen: dict[str, object] = {k: item[k] for k in _ALWAYS}  # type: ignore[literal-required]
    seen.update({k: item[k] for k in _VIEWER_MAY if k in item})  # type: ignore[literal-required]
    seen.update(mine=mine, play=play)
    if "asks" in item:
        seen["asks"] = {**item["asks"], "page": ""}
    if "stuck" in item and "part" not in item:
        seen["stuck"] = item["stuck"] if item["stuck"] in ("room", "disk") else "admin"
    # What an admin could no longer stop, nobody can.
    late = item["state"] == "almost_ready" and "stop" not in item["can"]
    done = late or item["state"] == "ready" or "arriving" in item
    seen["can"] = ["forget"] if mine and not done else []
    return cast(Item, seen)


def _held_by(found: Built, row: Row, parts: Sequence[Part]) -> Held | None:
    """What holds the *parts* of *row* up: a day's limit, a disk, or NZBGet."""
    if any(
        p.state == "waiting_for_space"
        or p.stuck == "room"
        or p.told in ("no_space", "unsure_no_space")
        for p in parts
    ):
        return "limit" if row.item["key"] in found.limited else "disk"
    stops = found.response.get("stops", ())
    if any(p.stuck == "disk" or p.asks or p.told == "library_away" for p in parts) or (
        "nzbget_full" in stops and any(p.download for p in parts)
    ):
        return "disk"
    # What is being put in its place has left NZBGet.
    fetching = any(
        p.download and p.download.status is not QueueStatus.IMPORTING for p in parts
    ) or any(p.told in (_NOT_SENT, _HELD_UP, _SETTING_UP) for p in parts)
    down = any(s == "no_nzbget" or s.startswith("nzbget_") for s in stops)
    return "nzbget" if fetching and (down or any(p.told == _HELD_UP for p in parts)) else None


def _admin_facts(
    found: Built, row: Row, names: Sequence[str], ids: Mapping[str, int]
) -> dict[str, object]:
    """What `_ADMIN_FACTS` names of *row*, which *names* asked for."""
    # Imported here: what that module reads imports this one.
    from mediaman.domain.downloads.waiting import split

    # A copy fetched by itself says nothing of what is waited for.
    parts = split(row)[0] or list(row.parts)
    downloading = sorted((p for p in parts if p.download), key=_lands)
    indexer = next(
        (
            found.indexers[p.download.ref]
            for p in downloading
            if p.download and p.download.ref in found.indexers
        ),
        None,
    )
    if row.item.get("stuck") == "other":
        failure = row.item.get("why", "")
    else:
        failure = next(
            (found.failures[p.search.ref] for p in parts
             if p.search and p.search.ref in found.failures),
            "",
        )  # fmt: skip
    return {
        "indexer": indexer,
        "askers": [{"id": ids[n], "name": n} for n in names if n in ids],
        "failure": failure,
        "held": _held_by(found, row, parts),
    }


def items(conn: sqlite3.Connection, found: Built, username: str, *, admin: bool) -> list[Item]:
    """The rows of *found* that *username* may see, as they are told them, in order. An admin
    sees everybody's and what nobody asked for, and a viewer what they asked for themselves,
    one held only as a mail notice too.
    What is ready is told where somebody asked for it, and one's own until it is begun."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository.asked import list_keys

    asked = _asked(conn)
    named = [(row, _names(row, asked)) for row in found.rows]
    others = {row.item["key"] for row, names in named if username not in names}
    mailed = list_keys(conn, username, others)
    keys = [key for row in found.rows for _, key in row.plays]
    begun, watched = _watched(conn, username, keys)
    ids = dict(conn.execute("SELECT username, id FROM admin_users")) if admin else {}
    listed: list[tuple[Row, Item]] = []
    for row, names in named:
        names = _asked_by_mail(row, names, username, mailed)
        mine = username in names
        if not admin and (not mine or row.item["group"] == "back"):
            continue
        if row.item["state"] == "ready" and (
            not names or (mine and all(key in begun for _, key in row.plays))
        ):
            continue
        told = _tell(row, names, username, watched, admin=admin)
        if admin:
            told = cast(Item, {**told, **_admin_facts(found, row, names, ids)})
        listed.append((row, told))
    listed.sort(key=lambda pair: _place(*pair))
    return [item for _, item in listed]


def told_outage(outage: str, *, admin: bool) -> str:
    """*outage* as a person is told it. A viewer is told that downloads are switched off, that
    nothing moves for now though asking works (``waiting``), that downloads go on but cannot be
    filed, or only that they are unavailable."""
    if admin or outage in ("", "off", "filing"):
        return outage
    return "waiting" if outage in ("client", "paused", "news_server") else "unavailable"


def stopped(found: Built, *, admin: bool) -> tuple[str, list[str]]:
    """The outage and what stops all downloading, as *found* has them and this person is told."""
    stops = list(found.response.get("stops", ()))
    outage = told_outage(found.outage, admin=admin)
    if admin:
        return outage, stops
    if outage == "off":
        outage = "unavailable"
    if outage or not stops:
        return outage, []
    # Never which: only that nothing new can be found, or when it can be again.
    return outage, stops if all(s.startswith("used_up") for s in stops) else ["find"]


def answer(
    conn: sqlite3.Connection, secret_key: str, username: str, *, admin: bool
) -> dict[str, object]:
    """The body of GET /api/downloads: what *username* may see of the list."""
    found = built(conn, secret_key)
    outage, stops = stopped(found, admin=admin)
    body: dict[str, object] = {
        "ok": True,
        "admin": admin,
        "outage": outage or None,
        "stops": stops,
        "setup": setup_note(conn, "admin" if admin else "viewer") or "",
        "items": items(conn, found, username, admin=admin),
    }
    if admin:
        body["rate"] = found.response.get("rate", 0)
    return body


def _fill(item: Item) -> int:
    """How much of the title's poster is filled: as far as its row says it is."""
    return 100 if item["state"] == "ready" else item["percent"] or 0


def _all_in(item: Item) -> int | None:
    """The minutes until all that downloads of the title is in; None when not known."""
    return item.get("left", item["minutes"])


def _listed_rows(
    conn: sqlite3.Connection,
    found: Built,
    told: Sequence[Item],
    of: Collection[str],
    *,
    admin: bool,
) -> dict[str, object]:
    """The rows of *told* with the keys *of*, without their episodes, each with the list's setup
    note and outage, which its words go by."""
    wanted = [i for i in told if i["key"] in of]
    if not wanted:
        return {}
    setup = setup_note(conn, "admin" if admin else "viewer") or ""
    outage = stopped(found, admin=admin)[0]
    return {
        i["key"]: {
            **{k: v for k, v in i.items() if k != "episodes"},
            "setup": setup,
            "outage": outage,
        }
        for i in wanted
    }


def last_listed(
    conn: sqlite3.Connection, username: str, of: Collection[str], *, admin: bool
) -> dict[str, object] | None:
    """As glance's "listed", of the last list built, however old: nobody is asked. None where
    none has been built."""
    if _held is None:
        return None
    found = _held[2]
    return _listed_rows(conn, found, items(conn, found, username, admin=admin), of, admin=admin)


def glance(
    conn: sqlite3.Connection,
    secret_key: str,
    username: str,
    *,
    admin: bool,
    row: Sequence[str] = (),
    of: Collection[str] = (),
    panel: bool = False,
) -> dict[str, object]:
    """What the header's chip, Downloads, the home page's row and the search are told: the
    titles *username* waits for as "rows", with their episodes where the *panel* is open, for an
    admin what is fetched by itself as "quiet", their own titles, at most twenty, and as "listed"
    the rows of the list with the keys *of*, without their episodes. *row* is the keys of the cards
    of their home page's row, in its order: those come first."""
    # Imported here: what that module reads imports this one.
    from mediaman.domain.downloads.waiting import episodes_of, waiting

    place = {key: n for n, key in enumerate(row)}
    found = built(conn, secret_key)
    listed = items(conn, found, username, admin=admin)
    waited = waiting(conn, found, listed, username, admin=admin, panel=panel)
    stands = {r["key"]: r for r in waited.rows}
    if admin:
        facts = {i["key"]: {k: i[k] for k in _ADMIN_FACTS} for i in listed}  # type: ignore[literal-required]
        for waited_row in waited.rows:
            cast("dict[str, object]", waited_row).update(facts[waited_row["key"]])
    own = sorted(
        (i for i in listed if i["mine"] and i["group"] != "back" and i["key"] not in waited.hushed),
        key=lambda i: place.get(i["key"], len(place)),
    )
    outage, stops = stopped(found, admin=admin)
    of_listed = _listed_rows(conn, found, listed, of, admin=admin)
    # A title that lands under an open panel is no row any more, and its numbers are pressed there.
    if panel:
        rows = {row.item["key"]: row for row in found.rows}
        for key, drawn in of_listed.items():
            if numbers := episodes_of(rows[key], found.outage):
                cast("dict[str, object]", drawn)["episodes"] = numbers
    told_own: list[dict[str, object]] = []
    for i in own[:20]:
        entry: dict[str, object] = {
            "key": i["key"],
            # By these the card's words for a search are the list's.
            "group": i["group"],
            "told": i.get("told", ""),
            "stuck": i.get("stuck"),
            "sought": i.get("sought"),
            "state": i["state"],
            "percent": i["percent"],
            "minutes": _all_in(i),
            "fill": _fill(i),
            "ready": i["ready"],
            "of": i["of"],
            # Of a show with no one season to name, ready and of count the first to land alone.
            "several": i["kind"] == "show" and i["season"] is None,
            "day": i.get("day"),
            "comes": i.get("comes"),
            "looking": i.get("looking", False),
            "play": i["play"],
            "left": None,
            "next_look": None,
            "out": None,
        }
        # What is waited for reads as its row says it, so that home and panel agree.
        if its := stands.get(i["key"]):
            entry.update(
                state=its["state"],
                percent=its["percent"],
                fill=its["percent"],
                left=its["left"],
                ready=its["ready"],
                of=its["of"],
                next_look=its["next_look"],
                out=its["out"],
            )
        told_own.append(entry)
    return {
        "rows": waited.rows,
        **({"quiet": waited.quiet} if admin else {}),
        "listed": of_listed,
        "setup": setup_note(conn, "admin" if admin else "viewer") or "",
        "rate": found.response.get("rate", 0) if admin else 0,
        "chip": {
            # The header's badge takes its colour from these, as the notes over the list do.
            "outage": outage or None,
            "stops": stops,
        },
        "own": told_own,
    }


# --- one title ---------------------------------------------------------------------------------


def _row_of(found: Built, key: str) -> Row | None:
    return next((row for row in found.rows if row.item["key"] == key), None)


def standing(conn: sqlite3.Connection) -> Built:
    """The list for how each title stands alone: as held, else read without what draws it."""
    if held := _fresh():
        return held
    return _gathered(conn)


def find(conn: sqlite3.Connection, secret_key: str, key: str) -> Row | None:
    """The row *key* of a current build, for a press on it: None when there is none. A press
    needs no poster, so it never waits for TMDB."""
    return _row_of(_fresh() or _build(conn, secret_key, ask_posters=False), key)


def one(
    conn: sqlite3.Connection, found: Built, key: str, username: str | None, *, admin: bool
) -> Item | None:
    """The row *key* as *username*, None for whoever holds a link, is told it, whoever asked
    for the title; None when nothing of it is on its way or lately arrived."""
    # Imported here: what that module reads imports this one.
    from mediaman.web.repository.asked import list_keys

    row = _row_of(found, key)
    if row is None:
        return None
    names = _names(row, _asked(conn))
    if username and username not in names:
        names = _asked_by_mail(row, names, username, list_keys(conn, username, {key}))
    watched = _watched(conn, username, [k for _, k in row.plays])[1] if username else set()
    told = _tell(row, names, username, watched, admin=admin)
    if not admin:
        return told
    ids = dict(conn.execute("SELECT username, id FROM admin_users"))
    return cast(Item, {**told, **_admin_facts(found, row, names, ids)})


def _of_season(row: Row, season: int) -> list[Part]:
    return [
        replace(p, episodes=tuple(e for e in p.episodes if e.season == season))
        for p in row.parts
        if any(e.season == season for e in p.episodes)
    ]


def _tell_season(item: Item, row: Row, number: int, outage: str) -> None:
    """Tell *item*, season *number* of *row*, of all that comes of that season, as the row is
    told of all of the show: a copy to replace one counts here as there."""

    def of(episodes: Iterable[EpisodeRef]) -> tuple[EpisodeRef, ...]:
        return tuple(e for e in episodes if e.season == number)

    _tell_all(
        item,
        _of_season(row, number),
        [replace(e, episodes=of(e.episodes)) for e in row.landed if of(e.episodes)],
        outage,
    )


def season(
    conn: sqlite3.Connection, secret_key: str, found: Built, key: str, number: int
) -> Item | None:
    """The row *key* as it stands for season *number* alone, with all an admin is told of it
    but whose it is and what they are asked; None when nothing of that season is on its way or lately arrived."""
    row = _row_of(found, key)
    if row is None or row.media is None:
        return None
    parts = _of_season(row, number)
    arrived = frozenset(e for e in row.arrived if e.season == number)
    if parts:
        cut = _row(row.media, row.item["title"], parts, outage=found.outage)
        _tell_season(cut.item, row, number, found.outage)
        cut = replace(cut, arrived=arrived, arrived_at=row.arrived_at)
    elif arrived:
        event = Event(
            0, row.arrived_at or now_utc(), EventKind.IMPORTED, "", row.media, row.item["title"],
            episodes=tuple(arrived),
        )  # fmt: skip
        cut = _arrival_row(row.media, row.item["title"], [event])
    else:
        return None
    try:
        engine = current.engine()
    except EngineError:
        return None
    drawn = _dress(conn, secret_key, engine, [cut], now_utc().date(), ask_posters=False)
    return drawn[0].item if drawn else None


def parts(
    found: Built, key: str, out: Mapping[int, int] | None = None
) -> dict[int, dict[str, object]]:
    """By season number, how each season of the row *key* stands: its state, percent, minutes,
    left, several (how many episodes come, where percent and left are of all of the season),
    looking, sought, told, day, stuck, why, room, last_look and next_look, and ``coming``, each episode
    that downloads with its percent: none of a download with every episode of its season that
    is out, by *out* (season to how many). A copy to take the place of one that is there brings
    nothing of a season, and is left out, also of the season alone that is all there."""
    row = _row_of(found, key)
    if row is None or row.media is None:
        return {}
    out = out or {}
    said: dict[int, dict[str, object]] = {}
    for number in sorted({e.season for p in row.parts if not p.another for e in p.episodes}):
        mine = [
            p
            for p in _of_season(row, number)
            if not (p.another or (p.download is not None and p.here.issuperset(p.episodes)))
        ]
        if not mine:
            continue
        item = _item(key, "show", row.item["title"], mine)
        _tell_season(item, row, number, found.outage)
        whole = out.get(number, 0)
        said[number] = (
            {
                k: item.get(k)
                for k in (
                    "state",
                    "percent",
                    "minutes",
                    "left",
                    "looking",
                    "sought",
                    "told",
                    "day",
                    "stuck",
                    "why",
                    "room",
                    "making",
                    "wait",
                    "last_look",
                    "next_look",
                )
            }
            | ({"asks": item["asks"]} if "asks" in item else {})
            | {"several": item.get("coming")}
            # Which of its episodes are there, and looked for or fetched to replace their files.
            | {"replacing": sorted({e.number for p in mine for e in p.here})}
            | {
                "coming": [
                    {"n": e.number, "percent": p.percent}
                    for p in mine
                    if p.download is not None and not (whole and len(p.episodes) >= max(whole, 2))
                    for e in p.episodes
                    if e not in p.here
                ]
            }
        )
    return said


__all__ = [
    "Built",
    "Episode",
    "Group",
    "Item",
    "Part",
    "Press",
    "Row",
    "Size",
    "State",
    "answer",
    "built",
    "built_generation",
    "find",
    "forget_built",
    "gather",
    "glance",
    "items",
    "one",
    "parts",
    "reset",
    "season",
]
