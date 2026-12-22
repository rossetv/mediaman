"""Radarr and Sonarr state for Watch, held for 30 seconds.

Both libraries are pulled whole on each build, which is too slow to repeat on every
discover row, search and title open. A download started from Watch calls
``invalidate()`` so the next answer shows it queued rather than the held state.
A service that gives no answer keeps what the view before had of it, for up to ``OLD_S``; with
none, its titles carry no download state. It is asked again in seconds, Sonarr alone when only it
gave none. Views are built behind the pages, without a page's time limit, and a page that cannot
wait for one is given the last one built.
"""

from __future__ import annotations

import contextvars
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import cast

from mediaman.domain import arr_or_engine
from mediaman.domain.acquisition import build as arr_build
from mediaman.domain.acquisition._types import ArrQueueItem, SonarrSeries
from mediaman.domain.acquisition.base import ArrClient
from mediaman.domain.acquisition.seasons import (
    SeasonQueue,
    queued_seasons,
    readable_queue,
    readable_seasons,
    show_seasons,
)
from mediaman.domain.acquisition.state import (
    ArrCaches,
    RadarrCaches,
    SonarrCaches,
    build_radarr_cache,
    build_sonarr_cache,
    download_state,
)
from mediaman.domain.engine.api import EngineUnavailable
from mediaman.domain.library.seasons import ShowSeasons
from mediaman.shared.deadline import time_left

logger = logging.getLogger(__name__)

TTL_S = 30.0
#: How long a Sonarr that gave no answer is left alone, and how long a page waits for a service
#: that gave none.
RETRY_S = 5.0
RETRY_WAIT_S = 1.0
#: How long past its time a view still comes back for that, and how long from when what takes the
#: place of an older one began pages wait for it.
OLD_S = 300.0
OLD_WAIT_S = 10.0

_lock = threading.Lock()
_memo: dict[str, _Held] = {}
# Bumped by invalidate(), so a build that started before it is not kept.
_generation = [0]
# The build in progress for each generation, and when it began; a caller of the same generation
# waits for it rather than pulling both libraries again.
_building: dict[int, tuple[Future[ArrView], float]] = {}
# The last build begun that no caller waits out.
_background: list[Future[ArrView]] = []


@dataclass(frozen=True, slots=True)
class ArrView:
    caches: ArrCaches
    #: The services ("radarr", "sonarr") set up and answering, so a title missing from
    #: one is truly not tracked there.
    answering: frozenset[str] = frozenset()
    #: The services not set up, unlike one that is and gave no answer.
    not_set_up: frozenset[str] = frozenset()
    #: The generation of the build that made this view; None for one not built here.
    generation: int | None = None
    season_queue: SeasonQueue = field(default_factory=dict)
    #: The TMDB ids of shows Sonarr gave a season of that cannot be read.
    odd_shows: frozenset[int] = frozenset()

    def is_current(self) -> bool:
        """Whether no invalidate has happened since this view was built."""
        return self.generation is not None and self.generation == _generation[0]

    def answers_for(self, kind: str) -> bool:
        """Whether the service that would fetch a title of *kind* answered."""
        return ("radarr" if kind == "movie" else "sonarr") in self.answering

    def state(self, kind: str, tmdb_id: int) -> tuple[str | None, int | None]:
        """(download state, percent done) of a TMDB title, as ``arr.state.download_state``."""
        return download_state("movie" if kind == "movie" else "tv", tmdb_id, self.caches)

    def prime(self, keys: Iterable[tuple[str, int]]) -> None:
        """Read ahead the state of the titles *keys*; the arr view holds them all already."""

    def sonarr_tracked(self, tmdb_id: int) -> bool:
        return tmdb_id in self.caches["sonarr_series"]

    def tvdb_id(self, tmdb_id: int) -> int | None:
        tvdb = self.caches["sonarr_series"].get(tmdb_id, {}).get("tvdbId")
        return tvdb if isinstance(tvdb, int) else None

    def tmdb_id_for_tvdb(self, tvdb_id: int) -> int | None:
        return next(
            (tid for tid, s in self.caches["sonarr_series"].items() if s.get("tvdbId") == tvdb_id),
            None,
        )

    def show_seasons(
        self, tmdb_id: int | None, tvdb_id: int | None, air_dates: Mapping[int, str | None]
    ) -> ShowSeasons | None:
        """What Sonarr has of a show's seasons, as ``seasons.show_seasons``; None for a show it
        does not track."""
        held = self.caches["sonarr_series"]
        key = tmdb_id if tmdb_id in held else None
        if key is None and tvdb_id:
            key = self.tmdb_id_for_tvdb(tvdb_id)
        if key is None:
            return None
        found = show_seasons(held[key], self.season_queue, air_dates)
        return replace(found, whole=found.whole and key not in self.odd_shows)

    def seasons_with_files(self, tmdb_id: int) -> set[int]:
        series = self.caches["sonarr_series"].get(tmdb_id, {})
        return {
            number
            for season in series.get("seasons", [])
            if (season.get("statistics") or {}).get("episodeFileCount", 0) > 0
            and (number := season.get("seasonNumber")) is not None
        }


@dataclass(frozen=True, slots=True)
class _Held:
    view: ArrView
    #: When both are asked again, and when Sonarr alone is if that is sooner.
    until: float
    again: float
    #: When what the view has of each answering service was read.
    read_at: Mapping[str, float] = field(default_factory=dict)
    #: The services set up that gave no answer when it was built.
    failed: frozenset[str] = frozenset()


def _client(
    build: Callable[[sqlite3.Connection, str], ArrClient | None],
    conn: sqlite3.Connection,
    secret_key: str,
) -> ArrClient | None:
    try:
        return build(conn, secret_key)
    # rationale: a bad stored setting must not stop the page; the title shows no arr state.
    except Exception:
        logger.warning("watch: an arr client cannot be set up", exc_info=True)
        return None


def _radarr(client: ArrClient | None) -> tuple[RadarrCaches, bool]:
    """Radarr's caches, and whether it is set up and answered."""
    try:
        return build_radarr_cache(client), client is not None
    # rationale: whatever Radarr or its cache fails with, titles still render without its state.
    except Exception:
        logger.warning("watch: Radarr unavailable; titles show no Radarr state", exc_info=True)
        return build_radarr_cache(None), False


class _SonarrRead:
    """A Sonarr client for the cache builder: gives it what has the shape it reads, and keeps
    what the builder has no place for."""

    def __init__(self, client: ArrClient) -> None:
        self._client = client
        self.queue: list[ArrQueueItem] = []
        self.odd_shows: set[int] = set()

    def get_series(self) -> list[SonarrSeries]:
        found = []
        for series in self._client.get_series():
            tmdb_id = series.get("tmdbId")
            seasons, whole = readable_seasons(series)
            if not whole and isinstance(tmdb_id, int):
                self.odd_shows.add(tmdb_id)
            if "seasons" in series and not whole:
                series = {**series, "seasons": seasons}
            if tmdb_id is None or isinstance(tmdb_id, int):
                found.append(series)
        return found

    def get_queue(self) -> list[ArrQueueItem]:
        self.queue = readable_queue(self._client.get_queue())
        return self.queue


@dataclass(frozen=True, slots=True)
class _Sonarr:
    caches: SonarrCaches
    queue: SeasonQueue
    odd_shows: frozenset[int]
    answered: bool


def _sonarr(client: ArrClient | None) -> _Sonarr:
    """What Sonarr holds, and whether it is set up and answered."""
    none = _Sonarr(build_sonarr_cache(None), {}, frozenset(), False)
    if client is None:
        return none
    try:
        read = _SonarrRead(client)
        caches = build_sonarr_cache(cast(ArrClient, read))
        return _Sonarr(caches, queued_seasons(read.queue), frozenset(read.odd_shows), True)
    # rationale: whatever Sonarr or its cache fails with, titles still render without its state.
    except Exception:
        logger.warning("watch: Sonarr unavailable; titles show no Sonarr state", exc_info=True)
        return none


def arr_view(
    conn: sqlite3.Connection,
    secret_key: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    wait_s: float | None = None,
) -> ArrView:
    """The held view, or one built now in the background. A caller waits for it no longer than
    *wait_s* nor the time ``answer_within`` set, then is given the view last built, or an empty one
    that answers for neither service. With *wait_s* one is built at a time, however often the view
    is dropped meanwhile. A held view past its time is built anew behind the pages, which wait
    for it no longer than ``RETRY_WAIT_S`` and are given the held one meanwhile.

    While the engine is on, the engine answers instead, and nobody is asked or held here."""
    if (engine_view := _engine_view()) is not None:
        return engine_view
    with _lock:
        held, now = _memo.get("arr"), clock()
        if held is not None and now < held.again:
            return held.view
        last = held or _memo.get("last")
        late = (
            last.view if last else ArrView({**build_radarr_cache(None), **build_sonarr_cache(None)})
        )
        old = held is not None and wait_s is None and now >= held.until + OLD_S
        if held is not None and wait_s is None:
            late, wait_s = held.view, RETRY_WAIT_S
        generation = _generation[0]
        future, began = _building.get(generation, (None, now))
        owner = future is None
        if future is None:
            if wait_s is not None and any(not behind.done() for behind in _background):
                return late
            future = Future()
            _building[generation] = (future, now)
            if wait_s is not None:
                _background[:] = [future]
        if old:
            wait_s = max(RETRY_WAIT_S, began + OLD_WAIT_S - now)
    if owner:
        try:
            # The clients are made here: the connection is this thread's own.
            if held is not None and (held.until <= now or "radarr" in held.failed):
                held = None
            radarr = None if held else _client(arr_build.build_radarr_from_db, conn, secret_key)
            sonarr = _client(arr_build.build_sonarr_from_db, conn, secret_key)
            args = (future, generation, radarr, sonarr, clock, held)
            # A new thread is outside the page's time limit, so a slow library is still read whole.
            threading.Thread(target=_build, args=args, name="watch-arr", daemon=True).start()
        except BaseException as exc:
            _failed(future, generation, exc)
    waits = [s for s in (wait_s, time_left()) if s is not None]
    try:
        return future.result(min(waits) if waits else None)
    except TimeoutError:
        return late


def held_arr_view() -> ArrView:
    """The view last built, however old and though invalidate() was called since, or an empty one
    when there is none: nobody is asked."""
    if (engine_view := _engine_view()) is not None:
        return engine_view
    with _lock:
        held = _memo.get("arr") or _memo.get("last")
    return held.view if held else ArrView({**build_radarr_cache(None), **build_sonarr_cache(None)})


def _engine_view() -> ArrView | None:
    """The engine's view while it is on; an empty one while it is on and not running yet, so no
    title shows a state; None when the arr code answers."""
    try:
        engine = arr_or_engine.engine_or_none()
    except EngineUnavailable:
        return ArrView({**build_radarr_cache(None), **build_sonarr_cache(None)})
    if engine is None:
        return None
    # Late import: the engine's view is built on this module's ArrView.
    from ._engine_view import EngineView

    return EngineView(
        {**build_radarr_cache(None), **build_sonarr_cache(None)},
        frozenset({"radarr", "sonarr"}),
        generation=_generation[0],
        engine=engine,
    )


def _build(
    future: Future[ArrView],
    generation: int,
    radarr_client: ArrClient | None,
    sonarr_client: ArrClient | None,
    clock: Callable[[], float],
    held: _Held | None,
) -> None:
    """Build the view; with *held* from what that has of Radarr. A service that gives no answer
    keeps what the view before had of it, for as long as that is not ``OLD_S`` old."""
    try:
        if radarr_client is None or sonarr_client is None:
            radarr, radarr_answered = _radarr(radarr_client)
            sonarr = _sonarr(sonarr_client)
        else:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="watch-sonarr") as pool:
                sonarr_read = pool.submit(contextvars.copy_context().run, _sonarr, sonarr_client)
                radarr, radarr_answered = _radarr(radarr_client)
                sonarr = sonarr_read.result()
        fresh = ArrView(
            {**radarr, **sonarr.caches}, season_queue=sonarr.queue, odd_shows=sonarr.odd_shows
        )
        with _lock:
            now = clock()
            before = _memo.get("arr") or _memo.get("last")
            parts = {
                "radarr": _part("radarr", radarr_client, radarr_answered, fresh, now, before, held),
                "sonarr": _part("sonarr", sonarr_client, sonarr.answered, fresh, now, before),
            }
            view = ArrView(
                cast(ArrCaches, {**parts["radarr"].caches, **parts["sonarr"].caches}),
                frozenset(name for name, part in parts.items() if part.read_at is not None),
                frozenset(name for name, part in parts.items() if part.not_set_up),
                generation,
                parts["sonarr"].view.season_queue,
                parts["sonarr"].view.odd_shows,
            )
            if _building.get(generation, (None,))[0] is future:
                del _building[generation]
                if _generation[0] == generation:
                    failed = frozenset(name for name, part in parts.items() if part.failed)
                    until = max(held.until, now + RETRY_S) if held else now + TTL_S
                    read_at = {n: p.read_at for n, p in parts.items() if p.read_at is not None}
                    again = now + RETRY_S if failed else until
                    _memo["arr"] = _Held(view, until, again, read_at, failed)
                    _memo.pop("last", None)
        future.set_result(view)
    # rationale: whatever breaks, callers waiting on the build must be let go.
    except BaseException as exc:
        logger.warning("watch: the Radarr and Sonarr view could not be built", exc_info=True)
        _failed(future, generation, exc)


@dataclass(frozen=True, slots=True)
class _Part:
    """What a view has of one service."""

    view: ArrView
    caches: Mapping[str, object]
    #: When it was read; None for a service with nothing to show.
    read_at: float | None
    not_set_up: bool = False
    failed: bool = False


def _part(
    name: str,
    client: ArrClient | None,
    answered: bool,
    fresh: ArrView,
    now: float,
    before: _Held | None,
    taken: _Held | None = None,
) -> _Part:
    """*name*'s part of a view: as just read, or, where it gave no answer, kept from *before*;
    from *taken* where it was not asked."""
    if taken is not None:
        read_at = taken.read_at.get(name)
        not_set_up = name in taken.view.not_set_up
        return _Part(taken.view, _of(name, taken.view), read_at, not_set_up)
    if client is None:
        return _Part(fresh, _of(name, fresh), None, not_set_up=True)
    if answered:
        return _Part(fresh, _of(name, fresh), now)
    read_at = before.read_at.get(name) if before else None
    if before is not None and read_at is not None and now - read_at < OLD_S:
        return _Part(before.view, _of(name, before.view), read_at, failed=True)
    return _Part(fresh, _of(name, fresh), None, failed=True)


def _of(name: str, view: ArrView) -> dict[str, object]:
    return {key: value for key, value in view.caches.items() if key.startswith(name)}


def _failed(future: Future[ArrView], generation: int, exc: BaseException) -> None:
    with _lock:
        if _building.get(generation, (None,))[0] is future:
            del _building[generation]
    future.set_exception(exc)


def invalidate() -> None:
    """Forget the held state, so the next answer asks Radarr and Sonarr again. held_arr_view()
    still has it until a view is built in its place."""
    with _lock:
        if (held := _memo.pop("arr", None)) is not None:
            _memo["last"] = held
        _generation[0] += 1
