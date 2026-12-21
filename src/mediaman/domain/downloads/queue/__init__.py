"""Merged NZBGet + Radarr/Sonarr download queue response.

Orchestrates fetching, matching, completion detection and hero selection, delegating to
items (card builders, NZBGet matching, DownloadsResponse), classify (search hints,
countdown bands, deep links) and nzb (NZBGet parsing, Arr matching, unmatched-NZB
accumulation).

The module-level state (_previous_queue, _previous_initialised, _state_lock) lives here
because the tests patch and assign those names on this package; keeping the state and
its mutators in the root avoids import-path workarounds. Public symbols remain
importable from here.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import TYPE_CHECKING, cast

import requests

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import _library_hold
from mediaman.domain.acquisition.base import ArrClient, ArrError
from mediaman.domain.acquisition.build import build_nzbget_from_db
from mediaman.domain.acquisition.completion import (
    _reset_unchecked,
    carry_queued_since,
    detect_completed,
    fetch_and_sync_recent_downloads,
    record_verified_completions,
)
from mediaman.domain.acquisition.fetcher import _forget_answers, fetch_arr_queue_result
from mediaman.domain.acquisition.fetcher._base import is_film_id
from mediaman.domain.acquisition.search_trigger import maybe_trigger_search
from mediaman.domain.acquisition.state import series_has_files, series_ready
from mediaman.domain.downloads.nzbget import NzbgetClient, NzbgetError
from mediaman.domain.downloads.queue.classify import (
    arr_base_urls as _arr_base_urls,
)
from mediaman.domain.downloads.queue.items import (
    DownloadsResponse,
    build_episode_dicts,
    nzb_matches_arr,
)
from mediaman.domain.downloads.queue.nzb import (
    add_unmatched_nzb_items as _add_unmatched_nzb_items,
)
from mediaman.domain.downloads.queue.nzb import (
    build_arr_items as _build_arr_items,
)
from mediaman.domain.downloads.queue.nzb import (
    parse_nzb_queue as _parse_nzb_queue,
)
from mediaman.domain.engine.api import (
    CLIENT_NOT_ANSWERING,
    CLIENT_PAUSED,
    Engine,
    EngineError,
    EngineUnavailable,
)
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.settings_reader import ConfigDecryptError
from mediaman.shared.time import now_utc

if TYPE_CHECKING:
    from mediaman.domain.acquisition._types import SonarrSeries
    from mediaman.domain.acquisition.fetcher import ArrCard, FetchResult
    from mediaman.domain.downloads.format import DownloadItem

logger = logging.getLogger(__name__)

__all__ = [
    "DownloadsResponse",
    "build_downloads_response",
    "build_episode_dicts",
    "build_nzbget_from_db",
    "downloads_subtitle",
    "fetch_arr_queue_result",
    "maybe_trigger_search",
    "nzb_matches_arr",
    "record_verified_completions",
]


# rationale: in-process snapshot of the previous NZBGet queue for completion
# detection; process restart resets it (reconcile-on-startup handles gaps);
# single-worker invariant.  _previous_initialised distinguishes "never polled"
# (startup — skip diff so a restart doesn't re-report every visible item as
# completed) from "polled at least once" (normal operation — diff is valid).
# All fields here are guarded by _state_lock below.
_previous_queue: dict[str, dict[str, object]] = {}
_previous_initialised: bool = False

# How long before it is first seen a download's file may be dated: an *arr dates a file before a
# slow import ends, and its clock may be behind. A file this new has only just arrived anyway.
_DATED_BEFORE_SEEN = timedelta(minutes=15)

# The cards each of Radarr and Sonarr last answered with, to know a download by while it is down.
_last_cards: list[ArrCard] = []

# What there is of each show by its title, as Sonarr last told, and until when that stands: an
# open page polls every two seconds, and need not read them each time. A read that fails is
# asked again sooner.
_READINESS_KEPT_SECONDS = 30.0
_READINESS_RETRY_SECONDS = 5.0
_show_readiness: dict[str, str] = {}
_readiness_kept_until: float | None = None

# The top card's id, which stays on top while it is coming in.
_last_hero = ""

_state_lock = threading.Lock()

# What a viewer is told while a service refuses its key or password, which only an admin can
# put right.
VIEWER_OUTAGE = "Downloads aren’t available"


def _reset_previous_queue() -> None:
    global \
        _previous_queue, \
        _previous_initialised, \
        _last_cards, \
        _show_readiness, \
        _readiness_kept_until, \
        _last_hero
    with _state_lock:
        _previous_queue = {}
        _previous_initialised = False
        _last_cards = []
        _show_readiness = {}
        _readiness_kept_until = None
        _last_hero = ""
    _reset_unchecked()
    _forget_answers()


def _remembered_cards(arr_result: FetchResult) -> list[ArrCard]:
    """Keep this poll's cards, and return those of the services that did not answer it."""
    global _last_cards
    listed = {card["dl_id"] for card in arr_result.cards}
    with _state_lock:
        remembered = [
            card
            for card in _last_cards
            if _service_of(card["dl_id"]) in arr_result.unreachable and card["dl_id"] not in listed
        ]
        _last_cards = [*arr_result.cards, *remembered]
    return remembered


def _library[T](client: ArrClient, what: str, read: Callable[[], list[T]]) -> list[T]:
    """*what* of *client*'s library as the poll just held it, or as read now."""
    held = _library_hold.held_list(client._url, what)
    return held if held is not None else read()


def _enrich_with_tmdb_ids(
    conn: sqlite3.Connection,
    current_map: dict[str, dict[str, object]],
    secret_key: str,
) -> None:
    """Stamp each Arr-sourced entry in *current_map* with its tmdb_id.

    record_verified_completions needs it to tell apart same-titled releases; otherwise
    the title-only fallback merges duplicates. The libraries are fetched lazily, only
    when an Arr-prefixed entry exists, and keyed by arr_id rather than the
    collision-prone title.

    Any exception is swallowed: a failure must not block completion detection, only
    narrow the disambiguation.
    """
    from mediaman.domain.acquisition.build import build_radarr_from_db as _build_radarr
    from mediaman.domain.acquisition.build import build_sonarr_from_db as _build_sonarr

    arr_ids_radarr = {
        v.get("arr_id")
        for v in current_map.values()
        if str(v.get("id", "")).startswith("radarr:") and v.get("arr_id")
    }
    arr_ids_sonarr = {
        v.get("arr_id")
        for v in current_map.values()
        if str(v.get("id", "")).startswith("sonarr:") and v.get("arr_id")
    }

    radarr_tmdb_by_arr_id: dict[int, int] = {}
    sonarr_tmdb_by_arr_id: dict[int, int] = {}

    if arr_ids_radarr:
        try:
            radarr_client = _build_radarr(conn, secret_key)
            if radarr_client:
                for m in _library(radarr_client, "movies", radarr_client.get_movies):
                    aid = m.get("id")
                    tid = m.get("tmdbId")
                    if isinstance(aid, int) and isinstance(tid, int):
                        radarr_tmdb_by_arr_id[aid] = tid
        except (SafeHTTPError, requests.RequestException, ArrError):
            logger.warning("tmdb-id enrichment: Radarr lookup failed", exc_info=True)

    if arr_ids_sonarr:
        try:
            sonarr_client = _build_sonarr(conn, secret_key)
            if sonarr_client:
                for s in _library(sonarr_client, "series", sonarr_client.get_series):
                    aid = s.get("id")
                    tid = s.get("tmdbId")
                    if isinstance(aid, int) and isinstance(tid, int):
                        sonarr_tmdb_by_arr_id[aid] = tid
        except (SafeHTTPError, requests.RequestException, ArrError):
            logger.warning("tmdb-id enrichment: Sonarr lookup failed", exc_info=True)

    for v in current_map.values():
        dl_id = str(v.get("id", ""))
        arr_id = v.get("arr_id")
        if not isinstance(arr_id, int) or not arr_id:
            continue
        if dl_id.startswith("radarr:"):
            tid = radarr_tmdb_by_arr_id.get(arr_id)
            if tid:
                v["tmdb_id"] = tid
        elif dl_id.startswith("sonarr:"):
            tid = sonarr_tmdb_by_arr_id.get(arr_id)
            if tid:
                v["tmdb_id"] = tid


def _service_of(dl_id: str) -> str:
    return {"radarr": "Radarr", "sonarr": "Sonarr"}.get(dl_id.partition(":")[0], "NZBGet")


def _maybe_record_completions(
    conn: sqlite3.Connection,
    current_map: dict[str, dict[str, object]],
    secret_key: str,
    *,
    unreachable: Collection[str] = (),
    matched_nzb_names: frozenset[str] = frozenset(),
) -> None:
    """Detect items that vanished since the last poll and record verified completions.

    The lock is held only to snapshot the previous queue and swap in the new one;
    Radarr/Sonarr I/O in record_verified_completions happens outside it, so a slow Arr
    cannot stall every /downloads request. Swapping first means a concurrent poll sees
    the new state and does not re-report the same completion.

    Arr-sourced entries get their tmdb_id before being stored, so the next call's
    detect_completed carries it through to verification instead of matching on the
    title.

    What a service in *unreachable* holds is unknown rather than empty: the previous
    snapshot's entries of it that *current_map* lacks are carried into the stored one
    unchanged, to be diffed on the next poll that reaches the service.

    An NZB-only id that vanished only because this poll matched its NZB to an Arr card
    (*matched_nzb_names*) is still downloading, so it is not reported as completed.
    """
    global _previous_queue, _previous_initialised

    answered = {k: v for k, v in current_map.items() if _service_of(k) not in unreachable}
    _enrich_with_tmdb_ids(conn, answered, secret_key)

    with _state_lock:
        previous_snapshot = _previous_queue
        previously_initialised = _previous_initialised
        carried = {k: v for k, v in previous_snapshot.items() if _service_of(k) in unreachable}
        stored = {**carried, **current_map}
        carry_queued_since(previous_snapshot, stored, now_utc() - _DATED_BEFORE_SEEN)
        for dl_id, item in stored.items():
            before = previous_snapshot.get(dl_id, {})
            # The dl_id is made of the title, which another film may have taken over.
            same = item.get("arr_id") and item.get("arr_id") == before.get("arr_id")
            if same and before.get("tmdb_id") and "tmdb_id" not in item:
                item["tmdb_id"] = before["tmdb_id"]
        _previous_queue = stored
        _previous_initialised = True

    if previously_initialised:
        completed = [
            c
            for c in detect_completed(previous_snapshot, stored)
            if c["dl_id"] not in matched_nzb_names
        ]
        record_verified_completions(conn, completed, secret_key)


def _readiness_of(series: SonarrSeries) -> str:
    if series_ready(series):
        return "ready"
    return "part" if series_has_files(series) else "unknown"


def _read_show_readiness(
    conn: sqlite3.Connection, secret_key: str, unreachable: Collection[str]
) -> dict[str, str]:
    """Return what there is of each show, by its title; as last told while Sonarr does not
    answer. Two shows of one title that differ are unknown.
    """
    from mediaman.domain.acquisition.build import build_sonarr_from_db

    global _show_readiness, _readiness_kept_until
    now = time.monotonic()
    with _state_lock:
        known, kept_until = _show_readiness, _readiness_kept_until
        if "Sonarr" in unreachable or (kept_until is not None and now < kept_until):
            return known
        # Held for the short wait while it is read, so a read that fails is soon asked again.
        _readiness_kept_until = now + _READINESS_RETRY_SECONDS
    try:
        client = build_sonarr_from_db(conn, secret_key)
        series = client.get_series() if client else []
    except (SafeHTTPError, requests.RequestException, ArrError):
        logger.warning("Failed to read which shows are complete", exc_info=True)
        return known
    read: dict[str, str] = {}
    for show in series:
        title, readiness = show.get("title") or "", _readiness_of(show)
        read[title] = readiness if read.get(title, readiness) == readiness else "unknown"
    with _state_lock:
        _show_readiness = read
        _readiness_kept_until = now + _READINESS_KEPT_SECONDS
    return read


def _mark_readiness(
    conn: sqlite3.Connection,
    recent: list[dict[str, object]],
    secret_key: str,
    unreachable: Collection[str],
) -> None:
    """Say of each recent item whether it is "ready", there in "part" (a show lacking episodes)
    or "unknown" (a show Sonarr has not told of, or has no file of).
    """
    shows = [
        item
        for item in recent
        if item["media_type"] == "series" and str(item["id"]).startswith("sonarr:")
    ]
    readiness = _read_show_readiness(conn, secret_key, unreachable) if shows else {}
    for item in recent:
        item["readiness"] = "ready"
    for item in shows:
        item["readiness"] = readiness.get(cast(str, item["title"]), "unknown")


UNMONITORED_HINT = "Not monitored in Sonarr"


def _mark_unmonitored(conn: sqlite3.Connection, items: Iterable[DownloadItem]) -> None:
    """Mark each of Sonarr's shows its last half-hourly look found not monitored."""
    from mediaman.domain.acquisition.self_care import unmonitored_series

    shows = [i for i in items if i["id"].startswith("sonarr:") and i["arr_id"]]
    off = unmonitored_series(conn) if shows else set()
    for item in shows:
        if item["arr_id"] in off:
            item["unmonitored"] = True
            if item["state"] == "searching":
                item["search_hint"] = UNMONITORED_HINT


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


def _names(services: list[str]) -> str:
    *rest, last = services
    return f"{', '.join(rest) + ' and ' if rest else ''}{last}"


def _outage_line(unreachable: list[str], refused: Collection[str] = ()) -> str:
    """Return "Can't reach Sonarr and NZBGet", "Can't sign in to Radarr", "Can't reach Sonarr or
    sign in to Radarr", or "" when everything answered. *refused* are those of *unreachable*
    that refused the key or password they were given: no fault of the network."""
    if not unreachable:
        return ""
    down = [name for name in unreachable if name not in refused]
    shut = [name for name in unreachable if name in refused]
    if not shut:
        return f"Can’t reach {_names(down)}"
    if not down:
        return f"Can’t sign in to {_names(shut)}"
    return f"Can’t reach {_names(down)} or sign in to {_names(shut)}"


def _is_set_up(
    conn: sqlite3.Connection, secret_key: str, build: Callable[[sqlite3.Connection, str], object]
) -> bool:
    """Whether the service has an address and a key; one whose key cannot be read is set up,
    and named as not answering."""
    try:
        return build(conn, secret_key) is not None
    except ConfigDecryptError:
        return True


def _read_nzbget(client: NzbgetClient) -> tuple[dict[str, object], list[dict[str, object]]]:
    return client.get_status(), client.get_queue()


# What the queue names as not answering while the engine cannot be read.
ENGINE_NAME = "the download engine"
ENGINE_DOWN = "Can’t reach the download engine"
# Of the engine's health, the problems that leave nothing downloading.
_CLIENT_DOWN = (CLIENT_NOT_ANSWERING, CLIENT_PAUSED)


def _engine_response(engine: Engine | None, why: str = "") -> DownloadsResponse:
    """The queue as the engine tells it; with no *engine*, the empty one of an engine that
    cannot be read, for *why*. Nothing is asked of Radarr, Sonarr or NZBGet."""
    from mediaman.domain.downloads.format import select_hero
    from mediaman.domain.downloads.queue.from_engine import engine_queue

    global _last_hero

    items: list[DownloadItem] = []
    upcoming: list[DownloadItem] = []
    recent: list[dict[str, object]] = []
    rate, outage, unreachable = 0, why, [ENGINE_NAME] if engine is None else []
    if engine is not None:
        try:
            items, upcoming, recent, rate = engine_queue(engine, now_utc())
            outage = " ".join(p for p in engine.health().problems if p in _CLIENT_DOWN)
        except EngineError:
            logger.warning("Failed to read the download engine's queue", exc_info=True)
            return _engine_response(None, ENGINE_DOWN)
    with _state_lock:
        kept = _last_hero
    hero, queue = select_hero(cast(list[dict[str, object]], items), kept)
    with _state_lock:
        _last_hero = cast(str, hero["id"]) if hero else ""
    return {
        "hero": hero,
        "queue": queue,
        "upcoming": cast(list[dict[str, object]], upcoming),
        "recent": recent,
        "subtitle": downloads_subtitle((1 if hero else 0) + len(queue), len(upcoming), outage),
        "unreachable": unreachable,
        "refused": [],
        "outage": outage,
        "downloads_set_up": {"movies": True, "shows": True},
        "rate": rate,
    }


def build_downloads_response(
    conn: sqlite3.Connection, secret_key: str, *, steady: bool = True
) -> DownloadsResponse:
    """Build the download queue with hero selection, merging NZBGet and Radarr/Sonarr
    queues by fuzzy title match and adding recent downloads from the database.

    While *steady*, a single answer Radarr or Sonarr misses is filled by its last, as
    ``fetch_arr_queue_result`` says; what acts on an item in Radarr or Sonarr asks for none.

    *secret_key* decrypts the stored API credentials. Returns {"hero", "queue",
    "upcoming", "recent", "subtitle", "unreachable", "refused", "outage",
    "downloads_set_up"}: unreachable names the services that did not answer, refused those
    of them that refused their key, outage says so in a line, and downloads_set_up says
    whether Radarr ("movies") and Sonarr ("shows") have an address and a key.
    """
    from mediaman.domain.acquisition.build import build_radarr_from_db, build_sonarr_from_db
    from mediaman.domain.downloads.format import select_hero
    from mediaman.domain.downloads.format._space import mark_space

    global _last_hero

    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable as exc:
        return _engine_response(None, str(exc))
    if engine is not None:
        return _engine_response(engine)

    # 1. Fetch the *arr queues, and NZBGet's queue + status beside them, so one that hangs
    # holds back none of the others.
    nzb_client = build_nzbget_from_db(conn, secret_key)
    with ThreadPoolExecutor(max_workers=1) as pool:
        nzb_read = pool.submit(_read_nzbget, nzb_client) if nzb_client else None
        arr_result = fetch_arr_queue_result(conn, secret_key, steady=steady)
    unreachable = list(arr_result.unreachable)
    refused = list(arr_result.refused)
    arr_base_urls_map = _arr_base_urls(conn, secret_key)

    # 2. What NZBGet said
    nzb_queue: list[dict[str, object]] = []
    nzb_status: dict[str, object] = {}

    if nzb_read:
        try:
            nzb_status, nzb_queue = nzb_read.result()
        except (SafeHTTPError, requests.RequestException, NzbgetError) as exc:
            logger.warning("Failed to fetch NZBGet queue/status", exc_info=True)
            unreachable.append("NZBGet")
            if isinstance(exc, SafeHTTPError) and exc.status_code in (401, 403):
                refused.append("NZBGet")

    raw_download_rate = nzb_status.get("DownloadRate", 0)
    download_rate = raw_download_rate if isinstance(raw_download_rate, int) else 0

    # 3. Parse NZBGet items, each paused while NZBGet's whole queue is.
    nzb_parsed = _parse_nzb_queue(nzb_queue, queue_paused=nzb_status.get("DownloadPaused") is True)

    # 4. Match arr cards to NZBGet entries; collect upcoming separately.
    # Pass maybe_trigger_search explicitly so monkeypatching it at the
    # mediaman.domain.downloads.queue module level is correctly intercepted by tests.
    remembered = _remembered_cards(arr_result)
    items, upcoming_items = _build_arr_items(
        conn,
        arr_result.cards,
        nzb_parsed,
        arr_base_urls_map,
        download_rate,
        secret_key,
        trigger_search=maybe_trigger_search,
        remembered=remembered,
        reused=frozenset(
            card["dl_id"]
            for card in arr_result.cards
            if _service_of(card["dl_id"]) in arr_result.stood_in
        ),
    )

    matched_nzb_names = frozenset(cast(str, nzb["dl_id"]) for nzb in nzb_parsed if nzb["_matched"])

    # 5. Add unmatched NZBGet items (manual additions with no Arr match).
    _add_unmatched_nzb_items(items, nzb_parsed, download_rate)

    _mark_unmonitored(conn, [*items, *upcoming_items])

    # 6. Completion detection.
    # Cast through a plain-dict view because completion-detection helpers
    # were typed against ``dict[str, object]`` before ``DownloadItem`` was
    # introduced; the runtime shape is identical.
    items_as_dicts = cast(list[dict[str, object]], items)
    current_map: dict[str, dict[str, object]] = {
        cast(str, item["id"]): item for item in items_as_dicts
    }
    # The upcoming too, for the poster of each that the app holds.
    by_id = {
        **current_map,
        **{i["id"]: cast(dict[str, object], i) for i in upcoming_items},
    }
    for card in [*arr_result.cards, *remembered]:
        if card["dl_id"] in by_id and "tmdb_id" in card:
            by_id[card["dl_id"]]["tmdb_id"] = card["tmdb_id"]
    _maybe_record_completions(
        conn,
        current_map,
        secret_key,
        unreachable=unreachable,
        matched_nzb_names=matched_nzb_names,
    )

    # 7. Hero selection
    with _state_lock:
        kept = _last_hero
    hero, queue = select_hero(items_as_dicts, kept)
    with _state_lock:
        _last_hero = cast(str, hero["id"]) if hero else ""

    # 8. Recent downloads (last 7 days), excluding anything actively in queue.
    active = {(cast(str, item["id"]), cast(str, item["title"])) for item in items_as_dicts}
    active_ids = {dl_id for dl_id, _ in active}
    # A film is told by its id: one of its title is not the one that arrived.
    active_titles = {title for i, title in active if not is_film_id(i, title)}
    recent = cast(
        list[dict[str, object]],
        fetch_and_sync_recent_downloads(conn, active_ids, active_titles, secret_key),
    )
    _mark_readiness(conn, recent, secret_key, unreachable)

    upcoming = cast(list[dict[str, object]], upcoming_items)
    outage = _outage_line(unreachable, refused)
    mark_space(conn, [*([hero] if hero else []), *queue])
    return {
        "hero": hero,
        "queue": queue,
        "upcoming": upcoming,
        "recent": recent,
        "subtitle": downloads_subtitle((1 if hero else 0) + len(queue), len(upcoming), outage),
        "unreachable": unreachable,
        "refused": refused,
        "outage": outage,
        "downloads_set_up": {
            "movies": _is_set_up(conn, secret_key, build_radarr_from_db),
            "shows": _is_set_up(conn, secret_key, build_sonarr_from_db),
        },
        "rate": download_rate,
    }
