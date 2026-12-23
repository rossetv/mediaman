"""The download queue as the pages read it: the engine's downloads, searches, coming titles
and recent imports, with the card to lead with.

The id of the leading card (_last_hero) lives here, so it stays on top while it is coming in.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast

from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    Health,
)
from mediaman.shared.time import now_utc, parse_iso_utc

if TYPE_CHECKING:
    from mediaman.domain.downloads.format import DownloadItem
    from mediaman.domain.engine.problems import Problem

logger = logging.getLogger(__name__)

__all__ = [
    "DownloadsResponse",
    "build_downloads_response",
    "downloads_subtitle",
    "goes_on_at",
]

_last_hero = ""

_state_lock = threading.Lock()

# What a viewer is told of an outage, whose cause only an admin can put right.
VIEWER_OUTAGE = "Downloads aren’t available"

# What the queue names as not answering while the engine cannot be read.
ENGINE_NAME = "the download engine"
ENGINE_DOWN = "Can’t reach the download engine"
# Of the engine's problems, those that keep what is downloading from arriving, by their codes:
# the client is out, or nothing can be filed.
_HOLDING = frozenset(
    {
        "no_nzbget",
        "nzbget_off",
        "nzbget_down",
        "nzbget_never",
        "nzbget_address",
        "nzbget_login",
        "nzbget_password_unreadable",
        "nzbget_no_history",
        "nzbget_paused",
        "nzbget_news_server",
        "nzbget_no_news",
        "not_started",
        "no_folders",
        "category_missing",
        "folder_unseen",
        "not_writable",
        "folder_missing",
        "folder_slow",
        "library_away",
        "cannot_file",
    }
)

# Of those, the ones under which the client still fetches: what comes cannot be filed.
_FILING = frozenset(
    {
        "nzbget_no_history",
        "no_folders",
        "category_missing",
        "folder_unseen",
        "not_writable",
        "folder_missing",
        "folder_slow",
        "library_away",
        "cannot_file",
    }
)


# Those of an indexer that has no searches left for now, and answers again by itself.
_USED_UP = frozenset({"indexer_used_up", "indexer_limited"})


def _stops(stopping: Sequence[Problem]) -> list[str]:
    """The codes of *stopping*, the problems that stop all downloading, as the pages know them.
    Where any indexer only waits for more searches, all of theirs are the one "used_up", with the
    time, after a space, when the first goes on, where that is known."""
    waits = [p.until for p in stopping if p.code in _USED_UP]
    codes: list[str] = []
    for p in stopping:
        # A missing TMDB key stops only asking for new titles.
        if p.code == "no_tmdb" or (waits and p.code.startswith("indexer_")):
            continue
        if p.asks:
            codes.append("library_unwritable" if p.asks.unwritable else "library_empty")
        elif p.code == "nzbget_paused" and p.what == "space":
            codes.append("nzbget_full")
        else:
            codes.append(p.code)
    if waits:
        first = min((at for at in waits if at), default=None)
        codes.append(f"used_up {first.isoformat()}" if first else "used_up")
    return codes


def goes_on_at(stops: Sequence[str]) -> datetime | None:
    """When searches that are used up start again, by *stops*; None where they are not, or it is
    not known."""
    at = next((s.partition(" ")[2] for s in stops if s.startswith("used_up")), "")
    return parse_iso_utc(at) if at else None


class DownloadsResponse(TypedDict):
    hero: dict[str, object] | None
    queue: list[dict[str, object]]
    upcoming: list[dict[str, object]]
    recent: list[dict[str, object]]
    subtitle: str
    unreachable: list[str]
    outage: str
    #: What stops all downloading: see ``_stops``.
    stops: list[str]
    #: Downloads are still fetched, and nothing of them can be filed.
    unfiled: bool
    #: The speed over everything that downloads, in bytes a second; 0 when not known.
    rate: NotRequired[int]
    #: The engine's health as this was built; absent where the engine could not be read. For
    #: what is told to admins alone, and never sent as it is.
    health: NotRequired[Health]


def _reset_previous_queue() -> None:
    global _last_hero
    with _state_lock:
        _last_hero = ""


def downloads_subtitle(active: int, coming: int, outage: str = "") -> str:
    """Build the page-header subtitle of *active* downloads in progress and *coming* ones
    scheduled.

    Something downloading gives "2 items in progress" (plus " · 3 coming soon" when
    releases are scheduled). Nothing downloading gives "Nothing downloading · 3 coming
    soon", or "" when nothing is scheduled either (the empty-state card says it all).
    An *outage* is named in place of "Nothing downloading", which nobody can then tell.
    """
    if active:
        line = f"{active} item{'s' if active != 1 else ''} in progress"
        if coming:
            line += f" · {coming} coming soon"
        return f"{line} · {outage[0].lower()}{outage[1:]}" if outage else line
    if coming:
        return f"{outage or 'Nothing downloading'} · {coming} coming soon"
    return outage


def _engine_response(engine: Engine | None, why: str = "") -> DownloadsResponse:
    """The queue as the engine tells it; with no *engine*, the empty one of an engine that
    cannot be read, for *why*."""
    from mediaman.domain.downloads.format import select_hero
    from mediaman.domain.downloads.queue.from_engine import engine_queue

    global _last_hero

    items: list[DownloadItem] = []
    upcoming: list[DownloadItem] = []
    recent: list[dict[str, object]] = []
    rate, outage, unreachable = 0, why, [ENGINE_NAME] if engine is None else []
    stops: list[str] = []
    unfiled = False
    health = None
    if engine is not None:
        try:
            items, upcoming, recent, rate = engine_queue(engine, now_utc())
            health = engine.health()
            found = health.found
            stopping = [p for p in found if p.level in ("stop", "setup")]
            holding = [p for p in stopping if p.code in _HOLDING]
            outage = " ".join(p.text for p in holding)
            unfiled = bool(holding) and all(p.code in _FILING for p in holding)
            stops = _stops(stopping)
        except EngineError:
            logger.warning("Failed to read the download engine's queue", exc_info=True)
            return _engine_response(None, ENGINE_DOWN)
    with _state_lock:
        kept = _last_hero
    hero, queue = select_hero(cast(list[dict[str, object]], items), kept)
    with _state_lock:
        _last_hero = cast(str, hero["id"]) if hero else ""
    response: DownloadsResponse = {
        "hero": hero,
        "queue": queue,
        "upcoming": cast(list[dict[str, object]], upcoming),
        "recent": recent,
        "subtitle": downloads_subtitle((1 if hero else 0) + len(queue), len(upcoming), outage),
        "unreachable": unreachable,
        "outage": outage,
        "stops": stops,
        "unfiled": unfiled,
        "rate": rate,
    }
    if health is not None:
        response["health"] = health
    return response


def build_downloads_response(conn: sqlite3.Connection, *, hints: bool = True) -> DownloadsResponse:
    """The download queue: {"hero", "queue", "upcoming", "recent", "subtitle", "unreachable",
    "outage", "rate"}. While the engine cannot be asked, because downloads are switched off, it
    is starting or it cannot be read, the queue is empty and outage says why. Without *hints*,
    for a caller that shows nobody how much room on which disk, the disks are not read for it."""
    try:
        engine = current.engine()
    except EngineUnavailable as exc:
        return _engine_response(None, str(exc))
    from mediaman.domain.downloads.queue.from_engine import key_of, label_films, ref_of
    from mediaman.domain.downloads.space import Space

    response = _engine_response(engine)
    hero = response["hero"]
    cards = cast("list[DownloadItem]", [*([hero] if hero else []), *response["queue"]])
    space = Space(conn, engine, hints=hints)
    for card in cards:
        space.mark(card, key_of(card), [ref_of(card)])
    label_films(conn, engine, [*cards, *cast("list[DownloadItem]", response["upcoming"])])
    return response
