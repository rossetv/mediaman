"""What a person waits for, a row a title, and what mediaman fetches by itself to take the place
of a file that plays.

Header, home row and panel say the very same of a title, so all three are told from these.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, NotRequired, TypedDict, get_args

from mediaman.domain.downloads import titles
from mediaman.domain.downloads.space import is_making
from mediaman.domain.downloads.titles import Asker, Built, Held, Indexer, Item, Part, Row
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    NO_ROOM_CAME,
    NOT_FETCHED,
    Engine,
    EngineUnavailable,
    EpisodeRef,
    QueueStatus,
)
from mediaman.shared.format import seconds_to_fetch
from mediaman.shared.time import now_utc
from mediaman.shared.title_states import most_telling

logger = logging.getLogger(__name__)

#: What ends the key of what is fetched by itself, so that its Stop ends that alone.
COPY_KEY = ":copy"

#: Where a title stands, in the order the list shows them.
WaitState = Literal[
    "placing", "downloading", "finding", "getting", "room", "waiting", "hold", "looking", "later"
]


#: The steps of being put in place, the earliest first: it ends last. "listing": Plex is yet to
#: list it.
_STEPS = ("queued", "checking", "repairing", "unpacking", "finishing", "adding", "listing")


class WaitSize(TypedDict):
    """Bytes."""

    done: int
    total: int


class WaitEpisode(TypedDict):
    season: int
    n: int
    name: str
    state: Literal["there", "arriving", "waiting", "missing"]
    play: str | None
    #: Of one arriving, each there only where known: how far its download is, the seconds left of
    #: it, a number that episodes of one download share, and the step it is at.
    percent: NotRequired[int]
    left: NotRequired[int]
    batch: NotRequired[int]
    step: NotRequired[str]


class WaitRow(TypedDict):
    """A title somebody waits for. A viewer's has no size or room_bytes, names nobody else and
    offers no copies."""

    key: str
    kind: Literal["film", "show"]
    title: str
    year: int | None
    href: str
    poster_url: str
    mine: bool
    #: The others who asked, for an admin.
    who: list[str]
    state: WaitState
    #: There, and true, while "finding": a copy is found, and waits to be sent to be downloaded.
    found: NotRequired[bool]
    percent: int
    #: Seconds until all of it that comes now is there; None where nothing tells.
    left: int | None
    #: There, and true, where something of the row will not be there when ``left`` has run out:
    #: it is looked for, found and in line, not out, or held.
    not_all: NotRequired[bool]
    size: WaitSize | None
    #: What still has to be freed for it.
    room_bytes: int | None
    #: There, and true, while titles are going for the room.
    making: NotRequired[bool]
    why: Literal["asked", "new_ep", "person_copy"]
    #: An admin's: the copy chosen by hand is coming; the last one chosen could not be had,
    #: as it was broken, or (only then there) as it was never fetched.
    hand: bool
    hand_broken: bool
    hand_unfetched: NotRequired[bool]
    #: An admin's, of what is looked for, also while more of it comes: whether copies exist and
    #: none fits, or none is offered; "" while no search has ended.
    none: Literal["", "rules", "nothing"]
    since: str | None
    next_look: str | None
    #: The day it is out, and of one that waits for it the words for that.
    out: str | None
    comes: NotRequired[str]
    #: The one season it is of, else None; how many of its episodes play, of how many there
    #: should be by now.
    season: int | None
    ready: int
    of: int
    seasons: list[int]
    play: str | None
    #: While "placing": the step it is at, and how far in percent.
    step: NotRequired[str]
    step_percent: NotRequired[int]
    #: An admin's, each there only where it holds: a search of it runs now, when it was last
    #: looked for, the last copy failed, why it is held (a viewer is told where it is a disk), and the folder mediaman could not write.
    now: NotRequired[bool]
    last_look: NotRequired[str]
    failed: NotRequired[bool]
    held_by: NotRequired[Literal["disk", "folder"]]
    asks: NotRequired[dict[str, str]]
    #: An admin's, always there on theirs: as on an `Item` of the list.
    indexer: NotRequired[Indexer | None]
    askers: NotRequired[list[Asker]]
    failure: NotRequired[str]
    held: NotRequired[Held | None]
    #: Only while the panel is open.
    eps: NotRequired[list[WaitEpisode]]
    #: "" where it is too late to stop it.
    press: Literal["", "stop", "forget"]
    look: bool
    copies: bool


class QuietPart(TypedDict):
    season: int
    n: int
    name: str


class QuietCopy(TypedDict):
    """A copy mediaman fetches by itself; the file there plays meanwhile."""

    key: str
    title: str
    kind: Literal["film", "show"]
    parts: list[QuietPart]
    percent: int
    left: int | None
    #: There where it is here, and its import waits for whoever watches the old file.
    step: NotRequired[Literal["watched"]]


@dataclass(frozen=True)
class Waited:
    rows: list[WaitRow]
    #: An admin's alone to be told.
    quiet: list[QuietCopy]
    #: The titles of which mediaman only fetches by itself: nobody waits for them.
    hushed: frozenset[str]


_ORDER: tuple[WaitState, ...] = get_args(WaitState)
# Which of a title's states speaks for it: what comes or waits its turn says more than what was
# only just asked for.
_TELLS: tuple[WaitState, ...] = (
    "placing", "downloading", "getting", "room", "waiting", "finding", "hold", "looking", "later"
)  # fmt: skip
# How a search ends with copies on offer, none of which is taken.
_NONE_FITS = frozenset({"none_taken", "unnamed_packs", "anothers"})
# Found, and not yet sent to be downloaded.
_BEING_SENT = frozenset({"client_busy", "news_server", "disk_setup"})
# What these say of their bytes counts for the time left.
_MOVES: frozenset[WaitState] = frozenset({"downloading", "waiting"})


def _asked_again(part: Part) -> bool:
    """Whether a person asked for this copy of what is there."""
    if part.download is not None:
        return part.download.asked
    return (
        part.another
        or part.told == "another"
        or (part.search is not None and part.search.outcome == "another")
    )


def split(row: Row) -> tuple[list[Part], list[Part]]:
    """The parts of *row* somebody waits for, and the downloads mediaman makes by itself."""
    waited: list[Part] = []
    quiet: list[Part] = []
    for part in row.parts:
        if row.item["group"] == "back":
            quiet.append(part)
        elif not part.replaces:
            waited.append(part)
        elif part.download is not None:
            # One that waits for whoever watches the old file plays meanwhile.
            (waited if _asked_again(part) and not part.download.waits else quiet).append(part)
        elif _asked_again(part):
            waited.append(part)
    return waited, quiet


def _state(part: Part, outage: str) -> WaitState:
    """Where *part* stands."""
    if part.state == "coming":
        return "later"
    if part.state == "waiting_for_space" or part.stuck == "room":
        return "room"
    if part.stuck == "disk" or part.asks or part.told == "library_away":
        return "hold"
    if (download := part.download) is not None:
        paused = download.status is QueueStatus.PAUSED and outage != "paused"
        if part.stuck or paused:
            return "getting"
        if part.state == "almost_ready":
            return "placing"
        return "downloading" if part.state == "downloading" else "waiting"
    if part.state == "queued":
        return "waiting"
    if part.told in ("no_space", "unsure_no_space"):
        return "room"
    if part.told in _BEING_SENT:
        return "finding"
    # A copy asked for that has no search of its own yet is being looked for.
    if not part.sought and (part.looking or part.search is None):
        return "finding"
    return "looking"


def _of_row(states: set[WaitState]) -> WaitState:
    # One is put in its place while others wait for theirs: more of it is to come.
    if "placing" in states and states & {"downloading", "waiting"}:
        return "downloading"
    return min(states, key=_TELLS.index)


def wait_of(parts: Sequence[Part]) -> WaitState:
    """Where all of *parts* stands, in the word the list, the title page and the cards go by."""
    return _of_row({_state(p, "") for p in parts})


def _percent(row: Row, parts: Sequence[Part], outage: str) -> int:
    """How far all of *parts* is, as every page gives it."""
    # A held one counts for what of it is here, as one that waits its turn does.
    shown = [replace(p, state="queued", stuck=None) if p.stuck else p for p in parts]
    item = titles._item(row.item["key"], row.item["kind"], row.item["title"], shown)
    if row.item["kind"] == "show":
        titles._tell_all(item, shown, row.landed, outage)
    return item["percent"] or 0


def _left(parts: Sequence[Part], outage: str) -> int | None:
    """Seconds until all that comes now of *parts* is here; None where nothing tells."""
    if outage or any(p.told == titles.IN_LINE for p in parts):
        return None
    going = [p.download for p in parts if p.download and _state(p, outage) in _MOVES]
    speed = sum(q.bytes_per_second for q in going)
    left = sum(max(q.remaining_bytes, 0) for q in going)
    return seconds_to_fetch(left, speed)


def _episodes(
    row: Row, parts: Sequence[Part], seasons: Sequence[int], outage: str
) -> list[WaitEpisode]:
    """The episodes of *seasons* that are there, come, or should be there by now."""
    of: dict[EpisodeRef, Part] = {}
    # A download says more of an episode than a search for it does.
    for part in sorted(parts, key=lambda p: p.download is None):
        for episode in part.episodes:
            of.setdefault(episode, part)
    today = now_utc().date()
    found: list[WaitEpisode] = []
    for season in seasons:
        keys = row.keys.get(season, {})
        for listed in titles._episodes(row.listed, row, keys, season, today):
            n = listed["n"]
            its = of.get(EpisodeRef(season, n))
            if its is None and listed["state"] == "waits":
                continue  # nothing brings it
            state: Literal["there", "arriving", "waiting", "missing"]
            if listed["state"] == "ready":
                state = "there"
            elif its is None:
                state = "arriving"
            elif its.download is not None:
                moving = _state(its, outage) in ("downloading", "placing")
                state = "arriving" if moving else "waiting"
            else:
                missing = its.sought and _state(its, outage) == "looking"
                state = "missing" if missing else "waiting"
            made: WaitEpisode = {
                "season": season,
                "n": n,
                "name": listed["name"],
                "state": state,
                "play": listed["play"],
            }
            if state == "arriving":
                _tell_arriving(made, parts, its, outage)
            found.append(made)
    return found


def _tell_arriving(
    episode: WaitEpisode, parts: Sequence[Part], its: Part | None, outage: str
) -> None:
    """Add to *episode* what is known of *its*, the one of *parts* that brings it."""
    if its is None or its.download is None:
        episode["step"] = "listing"
        return
    download = its.download
    episode["percent"] = download.progress
    episode["batch"] = next(n for n, part in enumerate(parts) if part is its)
    if not outage and (left := download.seconds_left) is not None:
        episode["left"] = left
    if download.step:
        episode["step"] = download.step


def episodes_of(row: Row, outage: str) -> list[WaitEpisode]:
    """The episodes of the seasons of *row* that something comes or has landed of, as a waited
    row has them; none of a film."""
    if row.item["kind"] != "show":
        return []
    seasons = {e.season for p in row.parts for e in p.episodes} | {e.season for e in row.arrived}
    return _episodes(row, row.parts, sorted(seasons), outage)


def _why(
    row: Row, parts: Sequence[Part], since: datetime | None
) -> Literal["asked", "new_ep", "person_copy"]:
    """Why the title of *parts* is waited for; *since* is when it was first asked for."""
    if any(p.replaces or p.another for p in parts):
        return "person_copy"
    coming = {e for p in parts for e in p.episodes}
    aired = {e.episode: e.air_date for e in row.listed}
    if since and coming and all((day := aired.get(e)) and day > since.date() for e in coming):
        return "new_ep"
    return "asked"


# The titles whose choice could not be read, so that each is logged once and not at every read.
_unreadable: set[str] = set()


def _log_once(key: str) -> None:
    """Log the error being handled, once for the title *key*."""
    if key not in _unreadable:
        _unreadable.add(key)
        logger.exception("the copy chosen by hand of %s could not be read", key)


def _by_hand(
    engine: Engine, row: Row, parts: Sequence[Part], seasons: Sequence[int]
) -> tuple[bool, str]:
    """Whether a copy of *row* chosen by hand is on its way among *parts*, and where none is, why
    the last one chosen could not be had; "" where it could."""
    assert row.media is not None  # a row somebody waits for has a title
    # A show of which only another copy is looked for names no season, and is asked of none.
    asked = seasons if row.media.kind == "tv" else (None,)
    choices = [c for s in asked if (c := engine.last_choice(row.media, s))]
    names = {p.download.release_name for p in parts if p.download}
    if any(c.release in names for c in choices):
        return True, ""
    return False, next((c.no_good for c in choices if c.no_good and not c.here), "")


def _tell_step(made: WaitRow, parts: Sequence[Part], states: Sequence[WaitState]) -> None:
    """Add to *made*, which is being put in place, the step it is at."""
    if not parts:
        made["step"] = "listing"
        return
    at = [
        p.download
        for p, state in zip(parts, states, strict=True)
        if state == "placing" and p.download and p.download.step
    ]
    if at:
        first = min(at, key=lambda q: _STEPS.index(q.step))
        made["step"] = first.step
        if first.step_percent is not None:
            made["step_percent"] = first.step_percent


def _held_by(
    parts: Sequence[Part], states: Sequence[WaitState]
) -> Literal["disk", "folder"] | None:
    """What holds those of *parts* that are held."""
    held = [p for p, its in zip(parts, states, strict=True) if its == "hold"]
    if any(p.asks for p in held):
        return "folder"
    return "disk" if any(p.stuck == "disk" or p.told == "library_away" for p in held) else None


def _tell_admin(
    made: WaitRow,
    item: Item,
    parts: Sequence[Part],
    states: Sequence[WaitState],
    looked: Sequence[Part],
) -> None:
    """Add to *made* what only an admin is told of how it stands."""
    if last := max((p.last_look for p in looked if p.last_look), default=None):
        made["last_look"] = last.isoformat()
    if made["state"] == "looking":
        if any(p.looking for p in looked):
            made["now"] = True
        if any(p.told == "failed" for p in looked):
            made["failed"] = True
    if "asks" in item:
        made["asks"] = item["asks"]


def _row(
    row: Row,
    item: Item,
    parts: Sequence[Part],
    outage: str,
    *,
    watched: set[str],
    since_asked: datetime | None,
    admin: bool,
    panel: bool,
    engine: Engine | None,
) -> WaitRow:
    """The row of the title of *row*, told to somebody as *item*, of which *parts* are waited
    for; with no *parts*, it is here and Plex is yet to list it."""
    states = [_state(p, outage) for p in parts]
    state = _of_row(set(states)) if states else "placing"
    # What is out later is not what the row's season and counts are of, beside what comes now.
    now_parts = [p for p in parts if p.state != "coming"] or parts
    episodes = {e for p in now_parts for e in p.episodes} if parts else set(row.arrived)
    show = item["kind"] == "show"
    seasons = sorted({e.season for e in episodes}) if show else []
    listed = _episodes(row, parts, seasons, outage)
    there = [e for e in listed if e["state"] == "there"]
    if show:
        unseen = (e for e in there if row.keys[e["season"]][e["n"]] not in watched)
        play = next((e["play"] for e in unseen), None)
    else:
        play = item["play"]
    looked = [p for p, its in zip(parts, states, strict=True) if its == "looking"]
    told = {p.told for p in looked if p.sought}
    downloads = [p.download for p in parts if p.download and p.download.size_bytes > 0]
    total = sum(q.size_bytes for q in downloads)
    remaining = sum(min(max(q.remaining_bytes, 0), q.size_bytes) for q in downloads)
    rooms = [p.room for p, its in zip(parts, states, strict=True) if its == "room" and p.room]
    short = (r.get("need") if r.get("togo") is None else r.get("togo") for r in rooms)
    needs = [n for n in short if isinstance(n, int)]
    can = titles._can(most_telling(p.state for p in parts), parts) if parts else []
    press: Literal["", "stop", "forget"] = ""
    if admin and "stop" in can:
        press = "stop"
    elif not admin and "forget" in item["can"]:
        press = "forget"
    made: WaitRow = {
        "key": item["key"],
        "kind": item["kind"],
        "title": item["title"],
        "year": row.year,
        "href": item["href"],
        "poster_url": item["poster_url"],
        "mine": item["mine"],
        "who": item.get("who", []),
        "state": state,
        "percent": _percent(row, parts, outage) if parts else 100,
        "left": _left(parts, outage) if state == "downloading" else None,
        "size": {"done": total - remaining, "total": total} if admin and total else None,
        "room_bytes": max(needs, default=None) if admin else None,
        "why": _why(row, parts, since_asked),
        "hand": False,
        "hand_broken": False,
        "none": ("rules" if told & _NONE_FITS else "nothing" if "none_found" in told else "")
        if admin
        else "",
        "since": min((p.since.isoformat() for p in looked if p.since), default=None),
        "next_look": min((p.next_look.isoformat() for p in looked if p.next_look), default=None),
        "out": min((p.day.isoformat() for p in parts if p.day), default=None),
        "season": seasons[0] if len(seasons) == 1 else None,
        "ready": len(there),
        "of": len(listed),
        "seasons": seasons,
        "play": play,
        "press": press,
        "look": admin and "look" in can,
        "copies": admin and state not in ("placing", "later"),
    }
    finding = [p for p, its in zip(parts, states, strict=True) if its == "finding"]
    if state == "finding" and all(p.told in _BEING_SENT for p in finding):
        made["found"] = True
    if state == "placing":
        _tell_step(made, parts, states)
    if admin:
        _tell_admin(made, item, parts, states, looked)
    # A viewer is told that part of the library is away, and of nothing else that holds it.
    if state == "hold" and (by := _held_by(parts, states)) and (admin or by == "disk"):
        made["held_by"] = by
    if state == "room" and any(is_making(p.room or {}) for p in parts):
        made["making"] = True
    # Only a download on its way has a time.
    moving = ("downloading", "waiting", "placing")
    if any(p.download is None or _state(p, outage) not in moving for p in parts):
        made["not_all"] = True
    if state == "later" and "comes" in item:
        made["comes"] = item["comes"]
    if engine and state not in ("placing", "later"):
        try:
            made["hand"], lost = _by_hand(engine, row, parts, seasons)
        except Exception:  # rationale: a mark on one row is not worth every admin's list
            lost = ""
            _log_once(item["key"])
        if lost in (NO_ROOM_CAME, NOT_FETCHED):
            made["hand_unfetched"] = True
        else:
            made["hand_broken"] = bool(lost)
    if panel and show:
        made["eps"] = listed
    return made


def _quiet(row: Row, item: Item, parts: Sequence[Part], outage: str) -> QuietCopy:
    names = {e.episode: e.title for e in row.listed}
    episodes = sorted({e for p in parts for e in p.episodes}, key=lambda e: (e.season, e.number))
    made: QuietCopy = {
        "key": item["key"] + COPY_KEY,
        "title": item["title"],
        "kind": item["kind"],
        "parts": [{"season": e.season, "n": e.number, "name": names.get(e, "")} for e in episodes],
        "percent": _percent(row, parts, outage),
        "left": _left(parts, outage),
    }
    if all(p.download and p.download.waits for p in parts):
        made["step"] = "watched"
    return made


def waiting(
    conn: sqlite3.Connection,
    found: Built,
    told: Sequence[Item],
    username: str,
    *,
    admin: bool,
    panel: bool,
) -> Waited:
    """Of *told*, the rows of *found* as *username* is told them, what is waited for, in the
    order the list shows it, and what is fetched by itself."""
    rows = {row.item["key"]: row for row in found.rows}
    keys = [k for i in told for numbers in rows[i["key"]].keys.values() for k in numbers.values()]
    watched = titles._watched(conn, username, keys)[1]
    asked = titles._asked(conn)
    now = now_utc()
    engine = None
    if admin:
        with contextlib.suppress(EngineUnavailable):
            engine = current.engine()
    waited: list[WaitRow] = []
    quiet: list[QuietCopy] = []
    hushed: set[str] = set()
    for item in told:
        row = rows[item["key"]]
        parts, by_itself = split(row)
        # Nobody waits for a day to come of what nobody asked for.
        if not (item["mine"] or item.get("who")):
            parts = [p for p in parts if p.state != "coming"]
        if by_itself:
            quiet.append(_quiet(row, item, by_itself, found.outage))
        just_in = (
            "arriving" in item
            and item.get("told") != titles.MISFILED
            and row.arrived_at is not None
            and now - row.arrived_at <= titles.LISTED_WITHIN
        )
        if not (parts or just_in):
            if row.parts:
                hushed.add(item["key"])
            continue
        spans = asked.get((row.media.kind, row.media.tmdb_id), ())
        since = min((at for _, at, done in spans if done is None), default=None)
        waited.append(
            _row(
                row,
                item,
                parts,
                found.outage,
                watched=watched,
                since_asked=since,
                admin=admin,
                panel=panel,
                engine=engine,
            )
        )
    waited.sort(
        key=lambda r: (
            _ORDER.index(r["state"]),
            float("inf") if r["left"] is None else r["left"],
            not r["mine"],
            r["title"].casefold(),
        )
    )
    quiet.sort(key=lambda q: q["title"].casefold())
    return Waited(waited, quiet, frozenset(hushed))
