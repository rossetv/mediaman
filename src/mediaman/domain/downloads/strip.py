"""What is downloading, short enough for every page to ask for: the Watch page's row and the
header's download chip.

One answer is shared by everybody and held for a few seconds, since making one asks Radarr,
Sonarr and NZBGet. What a service that does not answer had in hand stays as it last was, as
far as the Downloads page lists it too.
"""

from __future__ import annotations

import logging
import math
import re
import secrets
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import blake2b
from typing import Any, Literal

from mediaman.domain.acquisition.fetcher._base import film_tmdb_id
from mediaman.domain.downloads.format._types import WAITING_TO_IMPORT
from mediaman.domain.downloads.queue import VIEWER_OUTAGE
from mediaman.domain.downloads.queue.items import DownloadsResponse
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

HOLD_S = 4.0
# An answer older than this is how things last were.
STALE_S = 30.0
# A caller with no better to fall back on waits this long for the answer being made.
WAIT_S = 3.0
# A finished download is offered this long: the person has had time to see it, and what is not
# opened by then is in the library like the rest.
READY_S = 60 * 60
MAX_ITEMS = 20
# The ninth search comes some nine hours after the first, about when Downloads offers an admin
# to abandon the title. Everybody sees how often it was searched for.
STUCK_AFTER_SEARCHES = 9

STALE_LINE = "Can’t check downloads"
# For a release whose name says nothing that a person could read.
UNNAMED = "A download"

State = Literal[
    "downloading",
    "almost_ready",
    "needs_attention",
    "finding_copy",
    "queued",
    "searching",
    "stuck",
    "ready",
]

_ACTIVE: frozenset[State] = frozenset({"downloading", "almost_ready"})
_RANK: dict[State, int] = {
    "ready": 0,
    "downloading": 0,
    "almost_ready": 0,
    "needs_attention": 1,
    "finding_copy": 1,
    "queued": 1,
    "searching": 2,
    "stuck": 2,
}
_KEY_SALT = secrets.token_bytes(16)
# What is left of "[GROUP] Title - 01 [1080p]" once its quality is cut off.
_FANSUB = re.compile(r"\[[^\]]*\] (.+) \[")


class Unavailable(Exception):
    """Nothing is known yet, and the services have not answered."""


@dataclass(frozen=True, slots=True)
class StripItem:
    key: str
    title: str
    kind: Literal["movie", "show"]
    state: State
    percent: int = 0
    minutes_left: int | None = None
    line: str = ""
    held: bool = False
    ready_seconds: int | None = None
    poster_url: str = ""
    art_url: str = ""
    tmdb_id: int | None = None
    #: Its year, for its scores to be looked up by; None when not known.
    year: int | None = None
    #: Of one that is done: whether the library holds it, to be played.
    playable: bool = True
    #: What the queue knows it by: for what only NZBGet holds, the release's own name, which
    #: is told to nobody.
    dl_id: str = ""
    #: The title it opens, None when not known.
    ref: str | None = None
    href: str = "/downloads"
    #: Of one that needs attention: what Radarr or Sonarr says is wrong, and where to deal with
    #: it, which only an admin is told.
    attention: str = ""
    attention_hint: str = ""
    #: Of one that waits for room on its disk, or has room made for it: which; else "".
    space: str = ""
    #: Of one that needs attention: whether mediaman will look for another copy unasked.
    retrying: bool = False
    #: Of one that needs attention: what mediaman is doing about it, in a few words.
    fixing: str = ""
    #: Of one that is done: when, in epoch seconds, and how many bytes its file holds; None
    #: when not known.
    finished_at: float | None = None
    size_bytes: int | None = None
    #: Of a show: the seasons the queue lists episodes of, in order.
    seasons: tuple[int, ...] = ()
    #: Of one downloading: how many bytes it is in all; None when not known.
    bytes_total: int | None = None


@dataclass(frozen=True, slots=True)
class Strip:
    items: tuple[StripItem, ...] = ()
    outage: str = ""
    #: How many titles are coming soon: not downloading yet, so not among the items.
    soon: int = 0
    #: The kind ("movie" or "tv") and TMDB id of each of them, to say how many a person asked for.
    coming: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Answer:
    strip: Strip
    age_s: float


def _minutes_left(minutes: object) -> int | None:
    """The queue's minutes left, None where it gave none."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
        return None
    return minutes


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _int(value: object) -> int:
    return int(value) if isinstance(value, int | float) else 0


_UNITS = {"B": 1, "KB": 1 << 10, "MB": 1 << 20, "GB": 1 << 30, "TB": 1 << 40}


def _bytes_of(size: object) -> int | None:
    """The bytes of a size as the queue says it, "4.4 GB"; None when it says none."""
    number, _, unit = _text(size).partition(" ")
    try:
        n = float(number) * _UNITS[unit]
    except (KeyError, ValueError):
        return None
    return round(n) if n > 0 else None


def _state_of(item: Mapping[str, object]) -> State:
    state = item.get("state")
    if state == "downloading":
        return "downloading"
    if state == "almost_ready":
        return "almost_ready"
    if state == "needs_attention":
        return "needs_attention"
    if state == "finding_copy":
        return "finding_copy"
    # Only an item NZBGet does not hold names where it comes from. One paused waits as one
    # queued does, and its line says why.
    if state in ("queued", "paused"):
        return "queued"
    if not item.get("arr_source") and not _text(item.get("id")).startswith(_ENGINE):
        return "queued"
    return "stuck" if _int(item.get("search_count")) >= STUCK_AFTER_SEARCHES else "searching"


def _kind_of(item: Mapping[str, object]) -> Literal["movie", "show"]:
    return "movie" if item.get("media_type") == "movie" else "show"


# What the id of a download the engine lists begins with.
_ENGINE = "engine:"


def _is_arr(dl_id: str) -> bool:
    """Whether *dl_id* is of a title Radarr, Sonarr or the engine tracks, not a bare release."""
    return dl_id.startswith(("radarr:", "sonarr:", _ENGINE))


def _key_of(dl_id: str, tmdb_id: int | None) -> str:
    """What a page tells the item by. By its TMDB id where that is known, since two films may
    share the title an id is made of."""
    if not _is_arr(dl_id):
        name = dl_id.encode(errors="replace")
        return "nzb-" + blake2b(name, key=_KEY_SALT, digest_size=12).hexdigest()
    return f"{dl_id.partition(':')[0]}::{tmdb_id}" if tmdb_id else dl_id


def _title_of(item: Mapping[str, object]) -> str:
    """Its title; of a release whose name has nothing to strip, which may be no title at all,
    a plain word."""
    dl_id, title = _text(item.get("id")), _text(item.get("title"))
    if _is_arr(dl_id):
        return title
    if fansub := _FANSUB.fullmatch(title):
        title = fansub[1]
    whole = dl_id.replace(".", " ").replace("_", " ").strip().rstrip("- ")
    return UNNAMED if title in ("", whole) or title.startswith("-") else title


def for_viewer(item: Mapping[str, object]) -> dict[str, object]:
    """The id and title a viewer is told of *item*: for what only NZBGet holds they are made of
    the release's name, which is told to nobody but an admin."""
    dl_id = _text(item.get("id"))
    if _is_arr(dl_id):
        return {}
    return {"id": _key_of(dl_id, None), "title": _title_of(item)}


def _current(item: Mapping[str, object]) -> StripItem:
    state = _state_of(item)
    dl_id = _text(item.get("id"))
    # A second copy of a film may come without its TMDB id, which its id still carries.
    tmdb_id = _int(item.get("tmdb_id")) or film_tmdb_id(dl_id, _text(item.get("title")))
    # "Searched 12x · next attempt in ~4h"
    hint = _text(item.get("search_hint")).partition(" · ")[2] if state == "stuck" else ""
    waits = item.get("state_label") == WAITING_TO_IMPORT
    if item.get("state") == "paused":
        hint = _text(item.get("state_label"))
    elif state == "needs_attention":
        hint = _text(item.get("stopped"))
    space = _text(item.get("space"))
    return StripItem(
        key=_key_of(dl_id, tmdb_id),
        dl_id=dl_id,
        title=_title_of(item),
        kind=_kind_of(item),
        state=state,
        space=space,
        percent=max(0, min(100, _int(item.get("progress")))) if state in _ACTIVE else 0,
        minutes_left=_minutes_left(item.get("minutes_left")) if state == "downloading" else None,
        line=_text(item.get("state_label"))
        if space
        else WAITING_TO_IMPORT
        if state == "almost_ready" and waits
        else hint,
        poster_url=_text(item.get("poster_url")),
        tmdb_id=tmdb_id,
        attention=_text(item.get("attention")),
        attention_hint=_text(item.get("attention_hint")),
        retrying=item.get("retrying") is True and state == "needs_attention",
        fixing=_text(item.get("fixing")) if state == "needs_attention" else "",
        seasons=_seasons_of(item),
        bytes_total=_bytes_of(item.get("size_total")) if state == "downloading" else None,
    )


def _seasons_of(item: Mapping[str, object]) -> tuple[int, ...]:
    episodes = item.get("episodes")
    if not isinstance(episodes, list):
        return ()
    numbers = {e.get("season") for e in episodes if isinstance(e, dict)}
    return tuple(sorted(n for n in numbers if isinstance(n, int) and n > 0))


#: What a download that is done says until the library holds its title, to be played.
WAITING_LINE = "In your library soon"
_READY_LINES = {"part": "Some episodes ready", "unknown": WAITING_LINE}


def _ready(item: Mapping[str, object], before: StripItem | None, now: datetime) -> StripItem | None:
    """The item of a download that is done, for as long as it says so."""
    done = parse_iso_utc(_text(item.get("completed_at")))
    if done is None:
        return None
    left = READY_S - max(0.0, (now - done).total_seconds())
    if left <= 0:
        return None
    dl_id, readiness = _text(item.get("id")), _text(item.get("readiness"))
    tmdb_id = (
        (before.tmdb_id if before else None)
        or _int(item.get("tmdb_id"))
        or film_tmdb_id(dl_id, _text(item.get("title")))
    )
    return StripItem(
        key=_key_of(dl_id, tmdb_id),
        dl_id=dl_id,
        title=_title_of(item),
        kind=_kind_of(item),
        state="ready",
        percent=100,
        line=_READY_LINES.get(readiness, ""),
        ready_seconds=math.ceil(left),
        playable=readiness != "unknown",
        poster_url=_text(item.get("poster_url")) or (before.poster_url if before else ""),
        art_url=before.art_url if before else "",
        tmdb_id=tmdb_id,
        finished_at=done.timestamp(),
    )


def _was(
    dl_id: str, before: Sequence[StripItem], found: Mapping[str, StripItem]
) -> StripItem | None:
    """The one of *before* that is done; None when two of its title could be it."""
    gone = [i for i in before if i.dl_id == dl_id and i.key not in found]
    ready = [i for i in gone if i.state == "ready"] or gone
    return ready[0] if len(ready) == 1 else None


def collect(data: DownloadsResponse, before: Sequence[StripItem], now: datetime) -> list[StripItem]:
    """The items of *data*, in an order that moves nothing while its state stands: what is done
    or coming in, then what waits its turn, then what is looked for. *before* is the last
    answer's, for how far along what NZBGet held was while it does not answer. What *data* does
    not list is not held: the Downloads page cannot show it."""
    known = {item.key: item for item in before}
    down = data["unreachable"]
    found: dict[str, StripItem] = {}
    for raw in [*([data["hero"]] if data["hero"] else []), *data["queue"]]:
        item = _current(raw)
        if item.key in found:
            item = replace(item, key=f"{item.key}#{len(found)}")
        was = known.get(item.key)
        lost = "NZBGet" in down and item.state in ("searching", "stuck")
        if lost and was and was.state in ("downloading", "almost_ready", "queued"):
            item = replace(was, held=True)
        found[item.key] = item
    for raw in data["recent"]:
        ready = _ready(raw, _was(_text(raw.get("id")), before, found), now)
        if ready is not None:
            found.setdefault(ready.key, ready)
    place = {key: n for n, key in enumerate(known)}
    return sorted(found.values(), key=lambda i: (_RANK[i.state], place.get(i.key, len(place))))


def _downloading(items: Sequence[StripItem]) -> dict[str, int | None] | None:
    """How far along all that still downloads is, each by its bytes where every size is known,
    and the time left of the last to finish; None while nothing downloads."""
    down = [i for i in items if i.state == "downloading" and i.percent < 100]
    if not down:
        return None
    sizes = [i.bytes_total or 0 for i in down]
    weights = sizes if all(sizes) else [1] * len(down)
    done = sum(i.percent * w for i, w in zip(down, weights, strict=True))
    times = [i.minutes_left for i in down]
    return {
        "percent": round(done / sum(weights)),
        "minutes_left": None if None in times else max(t or 0 for t in times),
    }


def summary(items: Sequence[StripItem]) -> dict[str, Any]:
    active = [i.percent for i in items if i.state in _ACTIVE]
    ready = sum(i.state == "ready" and i.playable for i in items)
    idle = 100 if ready else 0
    return {
        "total": len(items),
        "active": len(active),
        "waiting": len(items) - len(active) - ready,
        "ready": ready,
        "percent": round(sum(active) / len(active)) if active else idle,
        "downloading": _downloading(items),
    }


def _tmdb_ref(item: StripItem) -> str | None:
    kind = "movie" if item.kind == "movie" else "tv"
    return f"tmdb-{kind}-{item.tmdb_id}" if item.ref and item.tmdb_id else None


def _shown(item: StripItem, *, admin: bool) -> dict[str, Any]:
    told = (item.state == "needs_attention" or bool(item.space)) and admin
    return {
        "key": item.key,
        "title": item.title,
        "kind": item.kind,
        "state": item.state,
        "percent": item.percent,
        "minutes_left": item.minutes_left,
        "line": item.line,
        "held": item.held,
        "ready_seconds": item.ready_seconds,
        "playable": item.playable,
        "ref": item.ref,
        "tmdb_ref": _tmdb_ref(item),
        "year": item.year,
        "href": item.href,
        "poster_url": item.poster_url,
        "art_url": item.art_url,
        "attention": item.attention if told else "",
        "attention_hint": item.attention_hint if told else "",
        "space": item.space,
        "retrying": item.retrying,
        "fixing": item.fixing,
        "finished_at": item.finished_at,
        "size_bytes": item.size_bytes,
        "seasons": list(item.seasons),
    }


def payload(
    answer: Answer,
    *,
    admin: bool = False,
    keep: Collection[str] = (),
    only: Collection[str] | None = None,
    soon: int | None = None,
) -> dict[str, Any]:
    """What a page is told: the same for an admin and a viewer, but that a viewer, as anyone
    not said to be an admin, is told of a service that does not answer only that downloads are
    not available, and of one that needs attention not what Radarr or Sonarr says of it. The
    items of *keep*'s keys are told past the first MAX_ITEMS too. With *only*, of those keys
    alone, counted as if there were no others. *soon* is how many titles are coming soon, when
    not all of them."""
    stale = answer.age_s > STALE_S
    items: list[StripItem] = []
    for item in answer.strip.items:
        if only is not None and item.key not in only:
            continue
        if item.ready_seconds is not None:
            left = math.ceil(item.ready_seconds - answer.age_s)
            if left > 0:
                items.append(replace(item, ready_seconds=left))
        else:
            items.append(replace(item, held=True) if stale else item)
    return {
        "summary": summary(items),
        "outage": VIEWER_OUTAGE
        if answer.strip.outage and not admin
        else answer.strip.outage or (STALE_LINE if stale else ""),
        "items": [
            _shown(item, admin=admin)
            for n, item in enumerate(items)
            if n < MAX_ITEMS or item.key in keep
        ],
        "soon": answer.strip.soon if soon is None else soon,
        "age_ms": round(answer.age_s * 1000),
    }


class Shared:
    """The one answer. One caller at a time makes it; meanwhile the others get the last."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Condition()
        self._strip: Strip | None = None
        self._made_at = 0.0
        self._next_at = 0.0
        self._making = False

    def get(self, make: Callable[[Strip], Strip]) -> Answer:
        """The answer, made by *make* from the last one when that is past its time. Raises
        Unavailable when there is none and none can be made."""
        with self._lock:
            if self._making:
                if self._is_stale():
                    self._lock.wait_for(lambda: not self._making, timeout=WAIT_S)
                return self._answer()
            if self._clock() < self._next_at:
                # A make that failed is held as an answer is, so the next ask does not wait again.
                return self._answer()
            self._making = True
        return self._make(make)

    def offer(self, make: Callable[[Strip], Strip], asked_at: float) -> Answer | None:
        """What stands once *make* has made it of what was read from *asked_at* on, unless it is
        being made or was since. Nobody is waited for; None when nothing is known."""
        with self._lock:
            mine = not self._making and (self._strip is None or asked_at >= self._made_at)
            if not mine:
                return None if self._strip is None else self._answer()
            if asked_at - self._made_at > STALE_S:
                self._strip = None  # nobody looked meanwhile: what it held may be long gone
            self._making = True
        try:
            return self._make(make)
        except Unavailable:
            return None

    def now(self) -> float:
        return self._clock()

    def _make(self, make: Callable[[Strip], Strip]) -> Answer:
        with self._lock:
            before = self._strip or Strip()
        made = None
        try:
            made = make(before)
        # rationale: the strip is optional chrome; a failed read keeps the last one and retries.
        except Exception:
            logger.warning("Failed to read what is downloading", exc_info=True)
        finally:
            with self._lock:
                self._making = False
                self._next_at = self._clock() + HOLD_S
                if made is not None:
                    self._strip, self._made_at = made, self._clock()
                self._lock.notify_all()
        with self._lock:
            return self._answer()

    def last(self) -> Answer | None:
        """The last answer, while it is not how things once were; nobody is asked."""
        with self._lock:
            return None if self._is_stale() else self._answer()

    def newest(self) -> Answer | None:
        """The last answer however old it is; nobody is asked."""
        with self._lock:
            return None if self._strip is None else self._answer()

    def clear(self) -> None:
        with self._lock:
            self._strip = None
            self._next_at = 0.0

    def _is_stale(self) -> bool:
        return self._strip is None or self._clock() - self._made_at > STALE_S

    def _answer(self) -> Answer:
        if self._strip is None:
            raise Unavailable
        return Answer(self._strip, self._clock() - self._made_at)


shared = Shared()
#: The same of what the Downloads page reads, with no titles looked up for it.
on_page = Shared()
