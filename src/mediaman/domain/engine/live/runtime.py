"""The running engine: its parts built from the saved settings, started in order, stopped in time.

What is built depends on the mode. In ``shadow`` the engine searches, reads RSS, refreshes
metadata and records what it would take, and nothing else: no grabber, download watcher,
importer or Plex scanner is built, the searches get a grabber that refuses every grab, no
given-up mail is closed and no root folder is marked. In ``on`` everything is built, with one
watcher made before anything can be sent, whether or not a download client is set up yet: the
client is read as it is saved at each use. A client whose ``KeepHistory`` reads 0 is sent
nothing (finished downloads would vanish before they could be imported).

The indexers are read again when the settings say they changed, and now and then besides.

``Runtime.start`` reaches the network (the client's ``KeepHistory``), so it runs on a thread of
its own. It never waits for a disk: one that hangs or fails holds up only its own library.
``Runtime.stop`` tells every part to stop at once and waits for them all against one deadline;
some parts wait on their threads without a limit, so each stop runs on a daemon thread of its
own. A stop asked for while the start is still going leaves the start to start nothing more.
Every engine thread is a daemon, so a part still busy at the deadline ends with the process,
and what it left half done is taken up again at the next start.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import cast

from mediaman.domain.engine import given_up_mail, test_run
from mediaman.domain.engine.api import EngineUnavailable, EventKind
from mediaman.domain.engine.clients.base import DownloadClient
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.daemon_pool import DaemonPool
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.gate import EngineMode, engine_mode
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.importing import cleanup
from mediaman.domain.engine.importing.mover import Mover
from mediaman.domain.engine.importing.plex_scan import PlexScanner
from mediaman.domain.engine.importing.run import Importer, mark_root
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.importing.workers import ImportWorkers
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import dubbed, namesakes, plex_paths, presence
from mediaman.domain.engine.live import actions, events, ticker
from mediaman.domain.engine.live.config import (
    DbStatusStore,
    SavedCategories,
    SavedClient,
    SavedPaths,
    build_slots,
    media_roots,
)
from mediaman.domain.engine.metadata.anime_lists import AnimeLists
from mediaman.domain.engine.metadata.refresh import (
    RefreshSources,
    refresh_title,
    run_due_refreshes,
)
from mediaman.domain.engine.metadata.tmdb import TmdbMetadataClient
from mediaman.domain.engine.metadata.tvmaze import TvmazeClient
from mediaman.domain.engine.metadata.xem import XemClient
from mediaman.domain.engine.restart import mark_switched_on, reconcile
from mediaman.domain.engine.search import wishes
from mediaman.domain.engine.search.rss import RssLoop
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.eviction.playing import PlayingNow, playing_now, plex_sessions
from mediaman.domain.library.metadata.build import build_plex_from_db
from mediaman.domain.library.scanner.scheduler import bring_library_sync_forward
from mediaman.platform.db import get_db
from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES
from mediaman.shared.settings_reader import get_string_setting, plex_is_configured
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

#: Titles one metadata pass refreshes at most; on a first run every title is due.
REFRESHES_PER_TICK = 10
SEARCH_EVERY_S = 60.0
#: How soon a move of files that a person asked for begins.
MOVES_EVERY_S = 5.0
QUEUE_EVERY_S = 300.0
REFRESH_EVERY_S = 300.0
SETTINGS_EVERY_S = 300.0
LEFTOVERS_EVERY_S = 60.0
LIBRARIES_EVERY_S = 300.0
PRUNE_EVERY_S = 3600.0
#: The anime list fetches itself only when a week old, so a daily ask is enough.
ANIME_LIST_EVERY_S = 86400.0
#: How long the start waits for what a killed copy left to be removed.
SWEEP_WAIT_S = 2.0


def _nothing() -> None:
    return None


def show_what_was_asked_for(conn: sqlite3.Connection, now: datetime) -> None:
    """Bring mediaman's library sync forward once Plex has had a minute to list an import
    somebody asked for: the sync's own turn may be half an hour away."""
    done = events.read_events(conn, since=now - timedelta(minutes=3), kinds={EventKind.IMPORTED})
    for event in done:
        if event.at > now - timedelta(minutes=1):
            continue
        asked = conn.execute(
            "SELECT 1 FROM engine_grabs WHERE tracking_id = ? AND asked = 1 UNION ALL"
            " SELECT 1 FROM user_download_requests WHERE media_type = ? AND tmdb_id = ?"
            " AND (done_at IS NULL OR done_at >= ?)",
            (
                event.ref,
                event.key.kind,
                event.key.tmdb_id,
                (now - timedelta(hours=1)).isoformat(),
            ),
        ).fetchone()
        if asked is not None:
            bring_library_sync_forward()
            return


@dataclass(frozen=True)
class RuntimeParts:
    """What a running engine is made of, for the facade that serves it.

    In ``shadow`` *grabber*, *watcher* and *workers* are None, *client_for* gives None (the
    download client is never touched) and *mapper* maps nothing. *client_for* and *mapper*
    follow the saved client. *slots* is the dict *reload_indexers* brings up to date in place.
    *reread_tmdb* takes up a TMDB token saved since.
    """

    mode: EngineMode
    connect: Callable[[], sqlite3.Connection]
    runner: SearchRunner
    grabber: Grabber | None
    watcher: Watcher | None
    workers: ImportWorkers | None
    client_for: Callable[[], DownloadClient | None]
    mapper: PathMapper
    slots: dict[int, IndexerSlot]
    #: The client's category for each kind of library.
    categories: Mapping[str, str] = field(default_factory=lambda: DEFAULT_CATEGORIES)
    reload_indexers: Callable[[], None] = _nothing
    reread_tmdb: Callable[[], None] = _nothing
    #: The indexers' failures, rests and counts, as the searches keep them.
    indexer_status: IndexerStatusService = field(
        default_factory=lambda: IndexerStatusService(DbStatusStore())
    )


class _Stopped(Exception):
    """A stop came while the start was still going."""


class _NoGrabs:
    """Stands in for the grabber where nothing may be sent: every grab is refused as the
    engine being unavailable, which blames no indexer and no release."""

    def __init__(self, why: str) -> None:
        self._why = why

    def grab(self, *_args: object, **_kwargs: object) -> str:
        raise EngineUnavailable(self._why)


class Runtime:
    """One engine run: ``start`` once, ``stop`` once."""

    def __init__(
        self,
        secret_key: str,
        data_dir: str,
        *,
        connect: Callable[[], sqlite3.Connection] = get_db,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._secret_key = secret_key
        self._data_dir = data_dir
        self._connect = connect
        self._clock = clock
        self._lock = threading.Lock()
        self._stopping = False
        #: The start raised: another run may go better.
        self.failed = False
        #: How to stop each part started so far.
        self._stops: list[Callable[[], object]] = []
        self._retries: DaemonPool | None = None
        #: The units whose retry waits for that thread.
        self._retry_waiting: set[Unit] = set()
        self.runner: SearchRunner | None = None
        self.rss: RssLoop | None = None
        self.ticker = ticker.Ticker()
        self._looking_over: threading.Thread | None = None
        self._moving: threading.Thread | None = None
        self.parts: RuntimeParts | None = None
        # The settings routes and the ticker both bring the indexers up to date.
        self._reload_lock = threading.Lock()
        self._tmdb_token = ""
        # A title added and the refresh job both take up a newly saved TMDB token.
        self._tmdb_lock = threading.Lock()
        #: The metadata clients, one set for the run: the refresh job and the facade share it.
        self.sources = RefreshSources(
            tmdb=None, tvmaze=TvmazeClient(), xem=XemClient(), anime=AnimeLists(data_dir)
        )

    @property
    def stopping(self) -> bool:
        return self._stopping

    # --- start ---------------------------------------------------------------

    def start(self) -> RuntimeParts | None:
        """Build and start the engine for the gate's mode; its parts, or None when it did
        not start (the reason is logged and mediaman runs on without it)."""
        try:
            parts = self._start(engine_mode())
        except _Stopped:
            parts = None
        except Exception:
            logger.exception("the engine could not start; mediaman runs on without it")
            self.failed = True
            parts = None
        with self._lock:
            if parts is not None and not self._stopping:
                self.parts = parts
                return parts
            stops, self._stops = self._stops, []
        _stop_all(stops, None)
        return None

    def _start(self, mode: EngineMode) -> RuntimeParts | None:
        if mode == "off":
            return None
        conn = self._connect()
        reconcile(conn, now=self._clock().isoformat())
        self._read_tmdb(conn)
        slots = build_slots(conn, self._secret_key, connect=self._connect)
        status = IndexerStatusService(DbStatusStore(self._connect), clock=self._clock)
        saved = SavedClient(self._connect, self._secret_key, self._clock)
        setup = saved.setup() if mode == "on" else None
        if setup is not None:
            try:
                saved.send_to()
            except EngineUnavailable as exc:
                logger.error("nothing is sent: %s", exc)
        if mode == "on":
            mark_switched_on(conn, now=self._clock().isoformat())
            actions.rekey_at_switch_on(
                conn,
                now=self._clock(),
                client=None if setup is None else setup.client,
                mapper=PathMapper([]) if setup is None else setup.mapper,
                secret_key=self._secret_key,
            )
        self._check_stop()

        grabber: Grabber | None = None
        watcher: Watcher | None = None
        workers: ImportWorkers | None = None
        mapper = PathMapper([])
        categories: Mapping[str, str] = DEFAULT_CATEGORIES

        def client_for() -> DownloadClient | None:
            now = saved.setup() if mode == "on" else None
            return None if now is None else now.client

        if mode == "on":
            if setup is None:
                logger.warning(
                    "no download client is turned on: the engine searches but grabs nothing"
                    " until one is"
                )
            mapper, categories = SavedPaths(saved), SavedCategories(saved)
            scanner = PlexScanner(
                self._connect,
                lambda c: build_plex_from_db(c, self._secret_key),
                to_plex=plex_paths.ToPlex(self._connect),
            )
            importer = Importer(
                self._connect,
                request_scan=scanner.request,
                next_release=self._retry_soon,
                renamed_alike=lambda job: (
                    None if (client := client_for()) is None else client.renamed_alike(job)
                ),
                playing=self._playing,
            )
            workers = ImportWorkers(importer)
            watcher = Watcher(
                self._connect,
                client_for,
                mapper,
                workers.hand_over,
                tidy=workers.tidy,
                next_release=self._retry_soon,
                categories=categories,
            )
            grabber = Grabber(
                None,
                slots,
                status,
                connect=self._connect,
                clock=self._clock,
                send_to=saved.send_to,
                look_in=client_for,
                on_sent=watcher.wake,
            )
            resumed = workers.resume_all()
            watcher.adopt(resumed)
            self._sweep_copies()
            self._launch(workers.start, workers.stop)
            self._launch(watcher.start, watcher.stop)
            self._launch(scanner.start, scanner.stop)
            self._launch(grabber.start, lambda: grabber.stop(timeout=2))
            given_up_mail.send_owed(conn)

        sender = (
            grabber
            if grabber is not None
            else cast(Grabber, _NoGrabs("the engine sends nothing in shadow"))
        )
        runner = self.runner = SearchRunner(
            list(slots.values()), status, sender, connect=self._connect, clock=self._clock
        )
        self._launch(runner.start, runner.stop)
        self._launch(lambda: None, self._stop_retries)
        rss = self.rss = RssLoop(slots, status, sender, connect=self._connect, clock=self._clock)
        self._launch(rss.start, lambda: rss.stop(timeout=2))

        def reload_indexers() -> None:
            with self._reload_lock:
                build_slots(self._connect(), self._secret_key, slots, connect=self._connect)
                runner.set_indexers(list(slots.values()))

        # What an engine test cut short by a restart left. On its own thread, as the download
        # client may be slow to answer; in shadow it is not asked, so only folders go.
        leftovers = threading.Thread(
            target=test_run.clear_leftovers,
            args=(
                self._data_dir,
                None if setup is None else setup.client,
                PathMapper([]) if setup is None else setup.mapper,
                media_roots(conn),
            ),
            name="engine-test-leftovers",
            daemon=True,
        )
        self._launch(leftovers.start, lambda: None)

        def test_leftovers() -> None:
            # What a test could not remove from NZBGet while it did not answer.
            if test_run.cleanup_due() and (now := saved.setup() if mode == "on" else None):
                test_run.retry_cleanup(
                    self._data_dir, now.client, now.mapper, media_roots(self._connect())
                )

        if mode == "on":
            self._register_mover(scanner)
            # Before any search: it says which libraries are there.
            self.ticker.register(
                "libraries",
                LIBRARIES_EVERY_S,
                lambda: presence.note_seen(self._connect(), mark_root),
            )
        self._register_jobs(runner, reload_indexers)
        self.ticker.register("test-leftovers", LEFTOVERS_EVERY_S, test_leftovers)
        self._launch(self.ticker.start, lambda: self.ticker.stop(timeout=2))
        return RuntimeParts(
            mode=mode,
            connect=self._connect,
            runner=runner,
            grabber=grabber,
            watcher=watcher,
            workers=workers,
            client_for=client_for,
            mapper=mapper,
            slots=slots,
            categories=categories,
            reload_indexers=reload_indexers,
            indexer_status=status,
            reread_tmdb=lambda: self._read_tmdb(self._connect()),
        )

    def _playing(self, conn: sqlite3.Connection) -> PlayingNow:
        """What plays now. Nothing plays on a Plex that is not set up."""
        configured = plex_is_configured(conn)
        return playing_now(
            conn, lambda: plex_sessions(conn, self._secret_key) if configured else []
        )

    def _sweep_copies(self) -> None:
        """Remove what killed copies left before any copy runs, or, on a disk slow to answer,
        after: so only files last written before now go, never one a copy has begun since."""
        # The sweep takes files over MIN_TEMP_AGE old; at that age from now, all of those are.
        then = (now_utc() + timedelta(seconds=cleanup.MIN_TEMP_AGE)).isoformat()
        importer = Importer(self._connect, clock=lambda: then)
        sweep = threading.Thread(
            target=importer.sweep_copies,
            args=(cleanup.MIN_TEMP_AGE,),
            name="engine-copy-sweep",
            daemon=True,
        )
        sweep.start()
        sweep.join(SWEEP_WAIT_S)

    def _check_stop(self) -> None:
        with self._lock:
            if self._stopping:
                raise _Stopped

    def _launch(self, start: Callable[[], object], stop: Callable[[], object]) -> None:
        """Start one part, unless a stop came, and keep how to stop it."""
        self._check_stop()
        start()
        with self._lock:
            self._stops.append(stop)

    # --- periodic work -------------------------------------------------------

    def _register_jobs(self, runner: SearchRunner, reload_indexers: Callable[[], None]) -> None:
        tk = self.ticker
        sources = self.sources

        def keep_going() -> bool:
            return not tk.stopping

        def queue() -> None:
            ticker.queue_due(self._connect(), self._clock())

        def room() -> None:
            wishes.search_again(self._connect(), self._clock(), runner.take_chosen)

        def upgrades() -> None:
            allowance.note_waiting(self._connect())

        def search() -> None:
            ticker.search_tick(self._connect(), runner, self._clock(), keep_going=keep_going)

        def refresh() -> None:
            conn = self._connect()
            self._read_tmdb(conn)
            run_due_refreshes(
                conn, self._clock(), REFRESHES_PER_TICK, sources, should_stop=lambda: tk.stopping
            )

        def anime_list() -> None:
            if sources.anime is not None and _has_anime(self._connect()):
                sources.anime.refresh()

        def look_over() -> None:
            # Not on the ticker's thread: it reads videos, and a disk that hangs would hold it.
            try:
                namesakes.look_over(self._connect(), should_stop=lambda: tk.stopping)
            except Exception:
                logger.exception("looking over the library's files failed")
            try:
                dubbed.look_over(self._connect())
            except Exception:
                logger.exception("looking for files in a language nobody asked for failed")

        def start_look_over() -> None:
            self._looking_over = threading.Thread(
                target=look_over, name="engine-ticker-look-over", daemon=True
            )
            self._looking_over.start()

        def looking_over() -> bool:
            return self._looking_over is not None and self._looking_over.is_alive()

        def prune() -> None:
            conn = self._connect()
            events.prune(conn, self._clock())
            if not looking_over():
                start_look_over()

        def judge_again() -> None:
            # A guide learned or a move ended: the files are not left as they were for an hour.
            if not looking_over() and namesakes.take_due(self._connect()):
                start_look_over()

        def show_asked() -> None:
            show_what_was_asked_for(self._connect(), self._clock())

        # Queueing runs before the search tick: jobs run in the order they are registered.
        tk.register("queue-searches", QUEUE_EVERY_S, queue)
        if engine_mode() == "on":
            tk.register("room-for-searches", SEARCH_EVERY_S, room)
            tk.register("upgrades-waiting", QUEUE_EVERY_S, upgrades)
        tk.register("search", SEARCH_EVERY_S, search)
        # Before the refresh, which may number a show by it.
        tk.register("anime-list", ANIME_LIST_EVERY_S, anime_list)
        tk.register("refresh", REFRESH_EVERY_S, refresh)
        tk.register("prune-events", PRUNE_EVERY_S, prune)
        tk.register("judge-again", SEARCH_EVERY_S, judge_again)
        tk.register("show-asked", SEARCH_EVERY_S, show_asked)
        tk.register("settings", SETTINGS_EVERY_S, reload_indexers)

    def _register_mover(self, scanner: PlexScanner) -> None:
        """Move files from the show they lie under to the one they are of, as a person asked."""

        def add_show(conn: sqlite3.Connection, tmdb_id: int, beside: int) -> None:
            self._read_tmdb(conn)
            actions.add_beside(
                conn, "on", tmdb_id, beside, now=self._clock(), sources=self.sources,
                refresh_title=refresh_title,
            )  # fmt: skip

        mover = Mover(
            self._connect,
            add_show=add_show,
            playing=self._playing,
            request_scan=scanner.request,
            clock=lambda: self._clock().isoformat(),
            should_stop=lambda: self.ticker.stopping,
        )

        def move() -> None:
            try:
                mover.run()
            except Exception:
                logger.exception("moving files between two shows failed")

        def move_due() -> None:
            # Not on the ticker's thread: a copy takes minutes.
            if (self._moving is None or not self._moving.is_alive()) and mover.due():
                self._moving = threading.Thread(target=move, name="engine-mover", daemon=True)
                self._moving.start()

        self.ticker.register("moves", MOVES_EVERY_S, move_due)

    def _read_tmdb(self, conn: sqlite3.Connection) -> None:
        """Make the TMDB client again when the saved token has changed; none once cleared."""
        # Held over the read too, so a caller never passes on a token whose client is not yet in.
        with self._tmdb_lock:
            token = get_string_setting(
                conn, "tmdb_read_token", secret_key=self._secret_key, default=""
            ).strip()
            if token != self._tmdb_token:
                self.sources.tmdb = TmdbMetadataClient(token) if token else None
                self._tmdb_token = token

    def _retry_soon(self, unit: Unit) -> None:
        """Grab the next release for a failed download on a thread of its own, since the
        grab fetches an NZB and the watcher or an import worker is asking."""
        with self._lock:
            if self._stopping:
                return
            if unit in self._retry_waiting:
                return  # the pass not yet begun takes in this failure too
            self._retry_waiting.add(unit)
            if self._retries is None:
                self._retries = DaemonPool(1, "engine-retry")
            pool = self._retries
        pool.submit(self._retry, unit)

    def _retry(self, unit: Unit) -> None:
        with self._lock:
            self._retry_waiting.discard(unit)
        runner = self.runner
        try:
            if runner is None:
                raise RuntimeError("the search runner is not built")
            runner.retry_next(unit, asked=False)
        except Exception:
            logger.exception("the next release could not be grabbed; a retry search is queued")
            search_state.enqueue(self._connect(), unit, "retry", self._clock().isoformat())

    def _stop_retries(self) -> None:
        with self._lock:
            pool, self._retries = self._retries, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)

    # --- stop ----------------------------------------------------------------

    def stop(self, timeout: float) -> bool:
        """Tell every part to stop and wait for them all within *timeout* seconds; True when
        all stopped in time. A part still busy at the deadline ends with the process."""
        with self._lock:
            self._stopping = True
            stops, self._stops = self._stops, []
        if _stop_all(stops, timeout):
            return True
        logger.warning(
            "the engine did not stop within %.0f s; leaving it to end with the process", timeout
        )
        return False


def _stop_all(stops: list[Callable[[], object]], timeout: float | None) -> bool:
    """Run every stop at once, each on a daemon thread; True when all returned within
    *timeout* seconds (None waits for them all) and none of them said it had not stopped."""
    unstopped: list[bool] = []
    threads = [
        threading.Thread(target=_stop_one, args=(stop, unstopped), name="engine-stop", daemon=True)
        for stop in stops
    ]
    for thread in threads:
        thread.start()
    ends = None if timeout is None else time.monotonic() + timeout
    for thread in threads:
        thread.join(None if ends is None else max(0.0, ends - time.monotonic()))
    return not unstopped and not any(thread.is_alive() for thread in threads)


def _stop_one(stop: Callable[[], object], unstopped: list[bool]) -> None:
    try:
        # A part's stop says False when its thread was still running at the part's own deadline.
        if stop() is False:
            unstopped.append(True)
    except Exception:
        logger.exception("an engine part failed to stop")


def _has_anime(conn: sqlite3.Connection) -> bool:
    """Whether a show is an anime or, as a Japanese one, may be: the list may be what numbers it."""
    return (
        conn.execute(
            "SELECT 1 FROM engine_series WHERE series_type = 'anime' OR original_language = 'ja'"
            " LIMIT 1"
        ).fetchone()
        is not None
    )
