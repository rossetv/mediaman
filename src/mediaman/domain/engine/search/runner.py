"""The fast path: a search runs as soon as it is asked for, on the runner's own threads.

A press writes its search job and returns; a job thread claims it, asks every indexer every
query at once and waits for them all, each call for at most ``PER_INDEXER_S`` from when it is
sent and the whole search for at most ``DEADLINE_S``; whatever has not answered by then is
dropped. It then judges what came back, ranks what it would take, keeps every release it saw
for ``CANDIDATES_KEPT`` and grabs the set that covers the most wanted episodes. The threads are
built by ``start``.

A press is meant to reach the download client within about 30 s: ``DEADLINE_S`` searching, then
no new grab starts once ``GRAB_BUDGET_S`` has gone on grabbing, and each fetch has its own
budget (``FETCH_BUDGET_S``). What a press leaves ungrabbed is queued as a retry search. A call
counts against an indexer's daily budget only once it is sent; one not sent by the deadline is
logged and not counted.

An indexer's health is settled once per search from all its answers, so one slow indexer is
counted as failing once, not once per query. All that nobody pressed for, the feed and a copy
check among it (unless a download a person asked for is under way), shares ``AUTOMATIC_SHARE`` of
each indexer's daily queries and downloads, counted apart from what a person presses for, so the
rest is kept for them (that share is one at least, so a limit of one has no rest). The feed goes first: what it has yet to read with of its part
(``RSS_SHARE``) is kept from presses and every other search. The backlog
and the sweep ask an indexer only while their queries are behind an even spread over the day of
``BACKLOG_PACE`` of what the feed leaves, so the new episodes find some at any hour. A search
of the backlog made without an indexer that had none left is owed to it, and is brought forward
once it has. A search a person asked for that the daily limits stopped says so; one nobody waits
for keeps its place until an indexer may be asked. A search that finds nothing is no failure.

What the first answers leave with no release is asked for further (see ``further``) by a search
a person waits for, and by one in a few of the others, as old posts seldom change. A press that
found a part grabs it first and leaves the rest to a search of its own.

While downloading cannot happen (see ``searches_wait``) no search starts: each waits in its
table and uses no try.

What each search found, the looks that grab nothing among them, is also kept in memory, up to
``KEPT_HITS`` releases for ``CANDIDATES_KEPT``, download links and all (the stored candidates
leave the links out, as they carry the indexer's key), so a failed download's next release is
grabbed by ``retry_next``, and a release a person picked is judged by ``verdict_for``, without
asking the indexers again. After a restart nothing is kept, and a retry search is queued
instead. When a person waits for that search (they asked for another copy, or for the
download that failed, or it is the rest of their press), it starts at once as a press does, and
may use what a press may.
Who waits is remembered in memory only, so after a restart it waits for its turn.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from itertools import zip_longest
from operator import itemgetter
from typing import Any, NamedTuple

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import (
    HOME_RULES,
    NOTHING_NEW,
    STOPPED,
    DailyLimitUsed,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    GrabRefused,
    Offers,
    Rejection,
    RejectionKind,
    Release,
    ReleaseGone,
    SearchAgain,
    TitleKey,
    Unheard,
    UnknownTitle,
    copy_id,
)
from mediaman.domain.engine.daemon_pool import DaemonPool
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.candidate import build_candidate, iso_utc
from mediaman.domain.engine.decide.rank import (
    are_one_upload,
    behind,
    best_set,
    fills_gaps,
    merge_twins,
    name_key,
    rank,
    spares_titles,
    uncovered,
)
from mediaman.domain.engine.decide.reading import scene_season
from mediaman.domain.engine.decide.specs import (
    a_surer_may_come,
    bettered,
    chosen,
    doubt_of,
    evaluate,
    in_doubt,
    unsure,
)
from mediaman.domain.engine.decide.types import (
    Candidate,
    Episode,
    Reason,
    Refusal,
    TitleContext,
    Unit,
    Verdict,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import (
    Grabber,
    HeldBack,
    LacksRoom,
    LibraryAway,
    WaitingFull,
    found_gone,
)
from mediaman.domain.engine.indexers.search import (
    REFUSED,
    UNSENT,
    IndexerOutcome,
    IndexerSlot,
    SearchCall,
    SearchHit,
    SearchRequest,
    SearchResult,
    search_calls,
)
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import UNKNOWN
from mediaman.domain.engine.release.upgrade import gives_up_language
from mediaman.domain.engine.search import few, turned_down, wishes
from mediaman.domain.engine.search.context import (
    NoProfile,
    aired_ids,
    holds_unaired,
    load_context,
    still_wanted,
    unit_for,
)
from mediaman.domain.engine.search.further import MAX_MORE, MAX_PAGES, MORE_FOR_ROOM, Further
from mediaman.domain.engine.search.queries import (
    episode_queries,
    every_query,
    movie_query,
    other_name_queries,
    searched_episodes,
    season_queries,
    yearless_movie_query,
)
from mediaman.domain.engine.search.space import free_bytes_for, has_room
from mediaman.domain.engine.search.wishes import Wish
from mediaman.domain.setup.progress import download_gaps
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

PER_INDEXER_S = 8.0
DEADLINE_S = 10.0
CANDIDATES_KEPT = timedelta(hours=6)
#: How long what a look at the copies found is shown again without asking the indexers.
LOOK_KEPT = timedelta(minutes=10)
#: The share of each of an indexer's daily limits all that nobody pressed for may use together.
AUTOMATIC_SHARE = 0.5
#: The feed's part of the daily queries, out of that share: the other searches have as much.
RSS_SHARE = 0.25
_COUNTING = threading.Lock()
#: The part of that share the backlog and the sweep are spread over the day. The rest is there
#: for an evening's new episodes, which would else wait for the next day.
BACKLOG_PACE = 0.85
#: The least time a search a person waits for spends on what the first answers left out.
FURTHER_S = 3.0
#: Of this many searches of a title nobody waits for, the first two look further, and only the
#: second by the name: most titles are found without, or by nobody.
FURTHER_EVERY = 4
#: How long after its last turn a title of a long backlog is asked for by a name again; about as
#: long as its searches are remembered.
NAME_AGAIN = planner.JOB_KEPT_FOR
#: A press starts no new grab once it has been grabbing this long; see ``FETCH_BUDGET_S``.
GRAB_BUDGET_S = 4.0
#: Pressed searches run side by side, up to this many; the queries come most useful first, and
#: those past ``MAX_QUERIES`` are left out and logged.
JOB_WORKERS = 2
MAX_QUERIES = 32
#: The most titles, and the most releases in all, kept in memory for ``retry_next``: one
#: title's search can find a thousand releases, and a backlog searches title after title.
KEPT_TITLES = 256
KEPT_HITS = 20_000
#: Rejections that say a release is not for this title, season or episode at all.
_NOT_THIS_TITLE = frozenset(
    {Reason.UNPARSED, Reason.WRONG_TITLE, Reason.NO_EPISODE, Reason.WRONG_SEASON}
)
_NOT_AIRED = Refusal(
    RejectionKind.PROFILE, "an episode it holds has not aired yet", Reason.NOT_AIRED
)
#: Refusals for what was downloaded before, which no file there bears on.
_SHUNNED = frozenset(
    {Reason.BLOCKLISTED, Reason.REPOST, Reason.LIKE_A_WRONG_ONE, Reason.GROUP_DOUBT}
)
#: How a search ends that looked and found nothing it would take.
_NOTHING = ("none_found", "none_taken", search_state.UNNAMED_PACKS, search_state.ALL_LEFT_OUT)
#: Why one a person chose is not taken now and may be later.
#: One chosen in a search of the whole show is also seen in those of its other seasons.
_PASSES = frozenset(
    {
        Reason.NO_SPACE,
        Reason.NO_SPARE_ROOM,
        Reason.QUEUED,
        Reason.NOT_AIRED,
        Reason.WRONG_SEASON,
    }
)
#: The most queries a search asks again for the releases chosen, but for the further pages of one.
AGAIN_MOST = 6
#: The searches that keep to an even spread over the day.
_SPREAD = frozenset({"backlog", "cutoff"})
#: The grab origin of a search's reason; one replacing a file is stored as an upgrade.
_ORIGINS = {"press": "press", "retry": "retry"}


@dataclass(frozen=True)
class _Found:
    hits: list[SearchHit]
    #: Whether any indexer answered any query.
    answered: bool
    #: What was asked first, and how each call ended.
    calls: list[SearchCall] = field(default_factory=list)
    outcomes: list[IndexerOutcome] = field(default_factory=list)
    #: When its time was up, on the monotonic clock.
    ends: float = 0.0
    #: The indexers a daily limit kept from being asked something.
    limited: frozenset[int] = frozenset()
    #: Later answers of indexers that now ask for a rest: it begins once what they offered is
    #: fetched, as a resting indexer is not asked for that either.
    rests: tuple[IndexerOutcome, ...] = ()
    #: The indexers that left a later question without an answer.
    unheard: frozenset[int] = frozenset()
    #: Each query read to its last page, as the indexer and the ``way`` it was asked, and each read
    #: at least as far as a search ever does.
    read: frozenset[tuple[int, str]] = frozenset()
    followed: frozenset[tuple[int, str]] = frozenset()

    @property
    def heard(self) -> frozenset[int]:
        """The indexers that answered all they were to be asked."""
        silent = {o.indexer_id for o in self.outcomes if o.status != "ok" or o.hollow}
        asked = {o.indexer_id for o in self.outcomes}
        return frozenset(asked) - silent - self.limited - self.unheard


class _Look(NamedTuple):
    """What a look at the copies of a title, or of a part of it, found, and who answered."""

    at: datetime
    hits: list[SearchHit]
    heard: frozenset[int]


class _Asked(NamedTuple):
    """What a look is for: the title, or one season or episode of it, as things stand now."""

    conn: sqlite3.Connection
    now: datetime
    ctx: TitleContext
    aired: frozenset[int]
    episodes: list[Episode]
    requests: list[SearchRequest]


def _read(outcomes: Iterable[IndexerOutcome]) -> frozenset[tuple[int, str]]:
    """The queries of *outcomes* that have no page more. A page is asked for only after the one
    before it was read."""
    return frozenset(
        (o.indexer_id, o.way)
        for o in outcomes
        if o.status == "ok" and o.next_offset is None and not o.hollow
    )


def searches_wait(conn: sqlite3.Connection) -> bool:
    """Whether searches are held back: with no indexer to ask or no client to send to, one
    would fetch nothing and still count as a try."""
    return any(gap.startswith(("indexer", "client")) for gap in download_gaps(conn))


#: What is said against a copy that is of one file, which ``bettered`` weighs episode by episode, or
#: of the room. Any other reason is against the whole copy.
_OF_ONE_FILE = frozenset(
    {
        Reason.NOT_AN_UPGRADE,
        Reason.SAME_RELEASE,
        Reason.COPY_STOPPED,
        Reason.FILE_KEPT,
        Reason.PASSED_OVER,
        Reason.NO_SPACE,
        Reason.NO_SPARE_ROOM,
    }
)


def _taking(
    verdict: Verdict,
    ctx: TitleContext,
    live: TitleContext,
    season: int | None,
    episode: int | None,
) -> tuple[Candidate, list[int], list[int], bool]:
    """What choosing the judged copy for a season or episode, or the film, takes: the copy, holding
    only those episodes, what was asked for, and those of it no download is under way for. *ctx*
    is what the copy is judged in, where all is wanted; *live* has what is wanted and coming. The
    last says that choosing it would fetch nothing, though none of it is on its way."""
    candidate = verdict.candidate
    if ctx.unit.kind == "movie":
        asked = [ctx.unit.title_id]
        held: tuple[int, ...] = (ctx.unit.title_id,)
    else:
        asked = [
            e.id
            for e in ctx.episodes
            if (season is None or e.season == season)
            and (
                e.id in candidate.episode_ids and e.id not in ctx.dropped
                if episode is None
                else e.number == episode
            )
        ]
        held = candidate.episode_ids
    coming = live.active
    free = [i for i in asked if i not in coming]
    nothing = False
    if candidate.season_pack and ctx.unit.kind == "tv":
        seasons = {e.season for e in ctx.episodes if e.id in asked}
        missing = {
            e.id
            for e in ctx.episodes
            if e.season in seasons and e.id in live.wanted and e.id not in ctx.standings
        }
        taken = (set(free) | missing) - coming
        lacks = any(
            e.aired and e.season in seasons and e.id not in {*ctx.standings, *ctx.dropped}
            for e in ctx.episodes
        )
        if episode is None and lacks:
            # While one is missing, a file goes only for a copy with nothing against it.
            barred = any(r.reason not in _OF_ONE_FILE for r in verdict.rejections)
            better = set() if barred else bettered(candidate, ctx)
            taken &= {i for i in asked if i not in ctx.standings} | better
            if not taken:
                nothing = coming.isdisjoint(candidate.episode_ids)
                free = []  # nothing of it is to be fetched
        kept = tuple(i for i in candidate.episode_ids if i in (taken or asked))
        candidate = replace(candidate, episode_ids=kept)
    else:
        # One post is taken whole: what else it holds is asked for with it.
        asked = [*dict.fromkeys([*asked, *held])]
        free = [] if coming.intersection(held) else free
    return candidate, asked, free, nothing


#: What is said of such a copy.
_NOTHING_NEW = Rejection(RejectionKind.PROFILE, NOTHING_NEW, Reason.NOTHING_NEW)


def _with_takes(
    release: Release, candidate: Candidate, ctx: TitleContext, free: list[int]
) -> Release:
    """*release* with what choosing it fetches and which files go for it; nothing where all of it
    that was asked for is on its way already."""
    if ctx.unit.kind == "movie":
        return replace(release, replaces_film=bool(free) and ctx.unit.title_id in ctx.sources)
    numbers = {e.id: EpisodeRef(e.season, e.number) for e in ctx.episodes}
    takes = [i for i in candidate.episode_ids if i in numbers] if free else []
    return replace(
        release,
        takes=tuple(numbers[i] for i in takes),
        replaces=tuple(numbers[i] for i in takes if i in ctx.sources),
    )


class ToTake(NamedTuple):
    """A copy chosen by hand, as it is to be taken."""

    #: Holding only the episodes choosing it takes.
    release: Release
    unit: Unit
    #: The episodes, or the film, asked for, and those of them no download is under way for.
    asked: list[int]
    free: list[int]
    #: It takes the place of a file.
    replaces: bool


class SearchRunner:
    def __init__(
        self,
        indexers: Sequence[IndexerSlot],
        status: IndexerStatusService,
        grabber: Grabber,
        *,
        connect: Callable[[], sqlite3.Connection] = get_db,
        clock: Callable[[], datetime] = now_utc,
        per_indexer_s: float = PER_INDEXER_S,
        deadline_s: float = DEADLINE_S,
    ) -> None:
        self._indexers = list(indexers)
        self._names = {s.id: s.name for s in indexers}
        self._status = status
        self._grabber = grabber
        # Called on the thread that uses it: get_db gives each thread its own connection.
        self._connect = connect
        self._clock = clock
        self._per_indexer_s = per_indexer_s
        self._deadline_s = deadline_s
        # The pressed searches' threads, made as presses come; each search's indexer calls get
        # threads of their own for as long as they run.
        self._pool: DaemonPool | None = None
        self._pending: deque[int] = deque()
        self._running = 0
        self._pending_lock = threading.Lock()
        #: Queued retry searches a person waits for, those to try what searches kept before
        #: asking the indexers, and what each may replace the files of; the job rows have no
        #: place for any of it.
        self._asked_jobs: set[int] = set()
        #: Those that are the rest of a press, which follow no failed download.
        self._rest_jobs: set[int] = set()
        self._kept_first: set[int] = set()
        #: Those for the next copy of one that failed, or another a person asked for.
        self._next_jobs: set[int] = set()
        self._first: dict[int, Callable[[sqlite3.Connection], object]] = {}
        self._replacing_jobs: dict[int, frozenset[int]] = {}
        #: When a retry was first asked of each: a waiting search it joined keeps its own time.
        self._retried: dict[int, str] = {}
        #: The episodes a press is to send ahead of the rest of its season.
        self._sooner: dict[int, frozenset[EpisodeRef]] = {}
        #: Of each search running, the indexers that answered and those a daily limit kept out.
        self._turns: dict[int, tuple[frozenset[int], frozenset[int]]] = {}
        #: The units pressed for that a search has yet to finish: what one already running takes
        #: for them is the person's too.
        self._pressed: set[Unit] = set()
        self._asked_lock = threading.Lock()
        #: What recent searches found, by title, oldest title first, for ``retry_next``.
        self._kept: OrderedDict[tuple[str, int], list[tuple[datetime, list[SearchHit]]]] = (
            OrderedDict()
        )
        #: The last look at the copies of each part of those titles, by its season and episode.
        self._looks: dict[tuple[str, int], dict[tuple[int | None, int | None], _Look]] = {}
        self._kept_lock = threading.Lock()

    def start(self) -> None:
        """Build the pool, which starts no thread until work comes; does nothing while it is
        already built."""
        if self._pool is not None:
            return
        self._pool = DaemonPool(JOB_WORKERS, "engine-search")

    def set_indexers(self, indexers: Sequence[IndexerSlot]) -> None:
        """Search these indexers from now on; a search already asking keeps the ones it began
        with."""
        slots = list(indexers)
        if slots != self._indexers:
            with self._kept_lock:
                self._looks.clear()
        self._indexers, self._names = slots, {s.id: s.name for s in slots}

    def stop(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        with self._pending_lock:
            self._pending.clear()

    # --- Searches that grab -----------------------------------------------

    def waited_for(self) -> frozenset[int]:
        """The jobs of another reason than a press that a person waits for."""
        with self._asked_lock:
            return frozenset(self._asked_jobs)

    def press(
        self,
        unit: Unit,
        *,
        requested_by: int | None = None,
        anew: bool = True,
        first: frozenset[EpisodeRef] = frozenset(),
    ) -> int:
        """Queue a search a person asked for, start that search at once and return its job id;
        a search left waiting from before does not go ahead of it. Without *anew* they did not ask
        for the unit again, so the wrong copies it had still hold it back. What holds an episode
        of *first* is sent ahead of the rest."""
        if anew:
            self._count_anew(unit)
            if unit.kind == "tv" and unit.season is not None:
                # Its failures count from here, so that a season which gave up can do so again.
                state.reset_attempts(
                    self._connect(), "tv", unit.title_id, self._clock().isoformat(),
                    season_number=unit.season,
                )  # fmt: skip
        self._pressed.add(unit)
        # Read after the reset: searches are counted from later than it.
        conn, now = self._connect(), self._clock().isoformat()
        search_state.note_press(conn, unit, now)
        with self._asked_lock:
            job_id = search_state.enqueue(conn, unit, "press", now, requested_by=requested_by)
            if first:
                self._sooner[job_id] = first | self._sooner.get(job_id, frozenset())
        self._start_now(job_id)
        return job_id

    def _count_anew(self, unit: Unit) -> None:
        """A person asks for *unit* again: the wrong copies it had do not hold it back any more."""
        if unit.kind == "tv" and unit.season is not None:
            conn = self._connect()
            with state.own_transaction(conn):
                state.count_anew(conn, unit.title_id, unit.season, self._clock().isoformat())

    def _start_now(self, job_id: int) -> None:
        if self._pool is not None and not searches_wait(self._connect()):
            with self._pending_lock:
                self._pending.append(job_id)
            self._dispatch()

    def _dispatch(self) -> None:
        """Start waiting presses while fewer than JOB_WORKERS searches run."""
        while True:
            with self._pending_lock:
                pool = self._pool
                if pool is None or not self._pending or self._running >= JOB_WORKERS:
                    return
                job_id = self._pending.popleft()
                self._running += 1
            try:
                future = pool.submit(self._run_pressed, job_id)
            except RuntimeError:
                with self._pending_lock:
                    self._running -= 1
                return
            # Also runs for a job ``stop`` cancels before it starts, so its slot is freed.
            future.add_done_callback(lambda _future: self._release_slot())

    def _release_slot(self) -> None:
        with self._pending_lock:
            self._running -= 1
        self._dispatch()

    def _run_pressed(self, job_id: int) -> None:
        try:
            self.run_job(job_id)
        except Exception:
            logger.exception("a pressed search failed")

    def run_next(self) -> str | None:
        """Run the waiting search that ranks first and return how it ended; None when none
        waits or searches are held back. A search for what is no longer wanted is closed
        unrun. While no indexer may be asked, only one a person waits for is run, to tell them
        so; while none has a query to spare for the backlog yet, that waits."""
        # The tick calls this even with nothing to search, so old results go then too.
        self._drop_expired()
        conn = self._connect()
        if searches_wait(conn):
            return None
        now = self._clock()
        if self._nobody_to_ask():
            job = self._claim_asked(conn, now)
        else:
            spare, first = self._to_ask(paced=True), None
            if spare & search_state.owes_turns(conn):
                missing = {w.unit for w in planner.wanted_lists(conn, now).missing}
                first = search_state.queue_owed(conn, spare, missing)
            tried = bool(spare) or not self._searching()
            with self._asked_lock:
                unpaced = frozenset(self._kept_first)  # they try what was found before
            job = search_state.claim_next(
                conn, now.isoformat(), backlog=tried, first=first,
                ahead=self._ahead(), unpaced=unpaced,
            )  # fmt: skip
            if first and job and first == Unit(job["kind"], job["title_id"], job["season_number"]):
                # Before it runs: however it ends, it is not to come first again.
                search_state.note_turns(conn, first, now.isoformat(), asked=spare, missed=())
        return None if job is None else self._execute(conn, job, now)

    def run_job(self, job_id: int) -> str | None:
        """Run the search *job_id* and return how it ended; None when it no longer waits,
        because another thread took it or it was closed, or while its library's disk is away:
        it then goes on waiting. So it does while enough of its title is on its way."""
        conn = self._connect()
        now = self._clock()
        if job_id in search_state.held(conn, now.isoformat(), self._ahead()):
            return None
        job = _claim(conn, job_id, now.isoformat())
        return None if job is None else self._execute(conn, job, now)

    def _ahead(self) -> frozenset[int]:
        """The jobs that wait for no other of their title: those with an episode a person pressed
        for, and those for a next or another copy."""
        with self._asked_lock:
            return frozenset(self._sooner) | self._next_jobs

    def _claim_asked(self, conn: sqlite3.Connection, now: datetime) -> sqlite3.Row | None:
        """Start the first waiting search that a person waits for, or that can be run from what
        was found, if there is one; not one for a library whose disk is away."""
        held = search_state.held(conn, now.isoformat(), self._ahead())
        with self._asked_lock:
            lined = frozenset(self._kept_first)
        for job in conn.execute(
            "SELECT * FROM engine_search_jobs WHERE started_at IS NULL AND finished_at IS NULL"
            " AND (reason IN ('press', 'retry') OR id IN (SELECT value FROM json_each(?)))"
            " ORDER BY priority DESC, created_at, id",
            (json.dumps(list(lined)),),
        ).fetchall():
            if job["id"] in held:
                continue
            unit = Unit(job["kind"], job["title_id"], job["season_number"])
            with self._asked_lock:
                asked = job["reason"] == "press" or job["id"] in self._asked_jobs
                rest = job["id"] in self._rest_jobs
            if (
                (job["id"] in lined and self._kept_hits(unit, now))
                or asked
                or (
                    not rest
                    and state.asked_items(
                        conn, job["kind"], job["title_id"], job["season_number"], job["created_at"]
                    )
                )
            ):
                return _claim(conn, job["id"], now.isoformat())
        return None

    def _execute(self, conn: sqlite3.Connection, job: sqlite3.Row, now: datetime) -> str:
        outcome = "error"
        try:
            outcome = self._put_off(conn, job, self._run(conn, job, now))
        except Exception:
            logger.exception("search %s failed", job["id"])
        finally:
            self._turns.pop(job["id"], None)
            state.finish_search_job(conn, job["id"], outcome, self._clock().isoformat())
            self._pressed.discard(Unit(job["kind"], job["title_id"], job["season_number"]))
        return outcome

    def _put_off(self, conn: sqlite3.Connection, job: sqlite3.Row, outcome: str) -> str:
        """Settle whose turn a search used, and return how it ended. One nobody waits for that a
        daily limit cut short before it found anything keeps its place, and was not made, with
        no indexer left to ask. Else it was, and the indexers the limit kept out owe it a
        turn."""
        asked, missed = self._turns.get(job["id"], (frozenset[int](), frozenset[int]()))
        nothing = (
            *_NOTHING,
            search_state.CHOSEN_GONE,
            search_state.CHOSEN_OVER,
            "unavailable",
            search_state.UNHEARD,
        )
        if outcome not in nothing:
            missed = frozenset()
        unit = Unit(job["kind"], job["title_id"], job["season_number"])
        if missed and self._nobody_to_ask():
            search_state.enqueue(conn, unit, job["reason"], job["created_at"])
            return search_state.DAILY_LIMIT
        if job["reason"] not in ("backlog", "retry"):
            missed = frozenset()
        search_state.note_turns(conn, unit, self._clock().isoformat(), asked=asked, missed=missed)
        return outcome

    def _run(self, conn: sqlite3.Connection, job: sqlite3.Row, now: datetime) -> str:
        unit = Unit(job["kind"], job["title_id"], job["season_number"])
        with self._asked_lock:
            asked = job["id"] in self._asked_jobs or job["reason"] == "press"
            replacing = self._replacing_jobs.pop(job["id"], frozenset())
            kept_first = job["id"] in self._kept_first
            next_copy = job["id"] in self._next_jobs
            self._next_jobs.discard(job["id"])
            self._asked_jobs.discard(job["id"])
            rest = job["id"] in self._rest_jobs
            self._rest_jobs.discard(job["id"])
            self._kept_first.discard(job["id"])
            first = self._first.pop(job["id"], None)
            sooner = self._sooner.pop(job["id"], frozenset())
            since = max(job["created_at"], self._retried.pop(job["id"], ""))
        # What a retry leaves in line is queued as of the last asking: its own time would lift a stop.
        line_at = None if job["reason"] == "retry" else job["created_at"]
        if replacing:
            replacing -= state.imported_since(conn, unit.kind, unit.title_id, since)
        chosen = replacing
        next_copy = (next_copy or job["reason"] == "retry") and not rest
        if next_copy:
            # A restart forgets what went with a queued job; the download it follows does not.
            theirs = state.asked_items(conn, unit.kind, unit.title_id, unit.season, since)
            asked, chosen = asked or bool(theirs), chosen | theirs
        if chosen:
            # Another copy they stopped since is asked for no more.
            stopped = _stopped_since(conn, unit, since)
            replacing, chosen = replacing - stopped, chosen - stopped
        if first is not None:
            try:
                first(conn)
            except Exception:
                # The next copy is fetched all the same; the watcher removes the old job.
                logger.exception("clearing up before search %s failed", job["id"])
        if kept_first and (hits := self._kept_hits(unit, now)):
            outcome = self._retry(
                conn, unit, hits, now,
                replacing=replacing, asked=asked, chosen=chosen, sooner=sooner,
                reason=job["reason"], requested_by=job["requested_by"], since=line_at,
                next_copy=next_copy,
            )  # fmt: skip
            if outcome in ("grabbed", search_state.IN_LINE):
                return outcome
        try:
            ctx = load_context(conn, unit, now)
        except UnknownTitle:
            return "unknown_title"
        except NoProfile:
            return "no_profile"
        # What a person wants another copy of is replaced, whether or not the job still says so,
        # and no longer once one was imported.
        replacing |= state.another_copy_of(conn, unit.kind, unit.title_id, chosen)
        aired = aired_ids(conn, unit, now)
        if unit.kind == "movie":
            if unit.title_id not in ctx.wanted:
                # A job run by its id skips claim_next's check that it is still wanted.
                return search_state.EVICTED if ctx.evicted else search_state.NOT_WANTED
            requests, episodes = [movie_query(ctx)], []
        else:
            # What is being replaced is searched for whatever file is there.
            looked = replace(
                ctx, standings={s: f for s, f in ctx.standings.items() if s not in replacing}
            )
            episodes = searched_episodes(looked, aired)
            if not episodes:
                return "nothing_wanted"
            requests = episode_queries(ctx, episodes)
        # Titles may have gone for this: it is asked for every way it can have been found.
        roomy = wishes.with_room_now(conn, unit, job["id"])
        spread = job["reason"] in _SPREAD and not roomy.slots
        kept_out = self._out_of_turn() if spread else frozenset[int]()
        if not asked:
            # What they offer could not be fetched today.
            kept_out |= {s.id for s in self._searching() if not self._spares(s)}
        found, left_out = self._search(requests, pressed=asked, kept_out=kept_out), False
        if found.answered:
            searches = search_state.search_progress(conn, unit).searches
            found, left_out = self._look_further(
                conn, found, ctx, aired, episodes, replacing=replacing, asked=asked,
                searches=searches, parts=job["reason"] == "press" and engine_mode() == "on",
                backlog=job["reason"] == "backlog", roomy=roomy.slots,
            )  # fmt: skip
            if again := self._beside_its_year(conn, found.hits, ctx, aired):
                # Unanswered, it leaves the film not fully looked for, which is not "nothing found".
                resting = frozenset(o.indexer_id for o in found.rests)
                more = self._search([again], pressed=asked, kept_out=kept_out | resting)
                found = replace(
                    more,
                    hits=[*found.hits, *more.hits],
                    outcomes=[*found.outcomes, *more.outcomes],
                    limited=found.limited | (more.limited - resting),
                    rests=found.rests,
                    unheard=found.unheard,
                    read=found.read | more.read,
                )
            found = self._as_it_was_found(conn, job, found, ctx, asked=asked, kept_out=kept_out)
        answered = frozenset(o.indexer_id for o in found.outcomes if o.status == "ok")
        self._turns[job["id"]] = answered, frozenset() if asked else found.limited
        if not found.answered:
            _choices_unheard(conn, job, now)
            self._settle(found.rests)
            return search_state.DAILY_LIMIT if asked and self._limits_used_up() else "unavailable"
        self._keep(unit, found.hits, now)
        ctx = _with_new_posts(conn, job, found, ctx)
        try:
            outcome = self._take(
                conn, job, found, ctx, aired, now,
                replacing=replacing, asked=asked, chosen=chosen, follows=not rest, sooner=sooner,
                next_copy=next_copy, since=line_at,
            )  # fmt: skip
        finally:
            self._settle(found.rests)
        had = roomy.indexers & {s.id for s in self._searching()}
        if outcome in _NOTHING and had - found.heard:
            _choices_unheard(conn, job, now)
            return search_state.UNHEARD
        waits = (search_state.NO_SPACE, search_state.UNSURE_NO_SPACE)
        if outcome in (*_NOTHING, "grab_failed", *waits):
            ended = _end_choices(conn, job, found, ctx, now)
            # What waits for room now is told of before what waited.
            outcome = ended if ended and outcome not in waits else outcome
        if left_out and outcome == "grabbed":
            self._start_now(self._queue_retry(unit, now, frozenset(), asked=asked, rest=True))
        return outcome

    def _take(
        self,
        conn: sqlite3.Connection,
        job: sqlite3.Row,
        found: _Found,
        ctx: TitleContext,
        aired: frozenset[int],
        now: datetime,
        *,
        replacing: frozenset[int],
        asked: bool,
        chosen: frozenset[int],
        follows: bool,
        sooner: frozenset[EpisodeRef],
        next_copy: bool,
        since: str | None,
    ) -> str:
        """Judge what a search found, keep it and grab the best of it; how the search ended.
        *follows* says a retry is for a download that failed."""
        unit = ctx.unit
        hits, stopped = found.hits, frozenset[int]()
        if replacing:
            # A replacement is never the release the files there came from.
            there = _file_sources(conn, unit)
            hits = [h for h in hits if _hit_key(h) not in there]
            stopped = state.given_up_items(conn, unit.kind, unit.title_id)
        follows = follows and asked and job["reason"] == "retry"
        enough = allowance.failed_enough(conn, unit) if follows else frozenset()
        judged = self._judge(conn, hits, ctx, aired, fills=True, replacing=replacing)
        verdicts = _for_what_is_missing(judged, ctx)
        tried = _still_tried(verdicts, ctx, stopped, enough)
        tried = self._past_stopped(conn, tried, ctx, aired, replacing, chosen)
        ranked = rank(
            (v.candidate for v in tried if self._may_take(conn, v, ctx, aired, replacing)),
            ctx,
            now=now,
        )
        if job["reason"] != "press":
            tried = [v for v in tried if not self._deleted(conn, v.candidate, ctx)]
        # What only want of room kept out is kept for longer: room is made for it, where what is
        # taken before it is held for room too.
        short = _short_of_room(conn, tried, ctx, aired, now)
        ways: dict[tuple[int, str], set[str]] = {}
        for hit in hits:
            ways.setdefault(_hit_key(hit), set()).add(hit.way)
        self._record(
            conn,
            job["id"],
            ctx,
            verdicts,
            [*ranked, *short],
            ways,
            now,
            wishes.KEPT if short else CANDIDATES_KEPT,
        )
        turned_down.note(conn, verdicts, ctx, now)
        if not verdicts:
            return "none_found"
        if not ranked:
            ended = _none_taken(conn, ctx, verdicts, tried)
            if ended == search_state.NO_SPACE:
                wishes.keep_found(conn, job["id"], now)
            self._keep_another(conn, tried, ctx, aired, replacing, now)
            return ended
        ended = self._grab(
            ranked, ctx, job["reason"], job["requested_by"],
            asked=asked, chosen=chosen, sooner=sooner, since=since,
            next_copy=next_copy,
        )  # fmt: skip
        if ended == search_state.NO_SPACE:
            wishes.keep_found(conn, job["id"], now)
        if ended in ("grabbed", "grab_failed", search_state.NO_SPACE):
            self._keep_another(conn, tried, ctx, aired, replacing, now)
        if ended == "grab_failed" and _only_unnamed_packs(conn, ctx, verdicts):
            return search_state.UNNAMED_PACKS
        return ended

    def _keep_another(
        self,
        conn: sqlite3.Connection,
        tried: Iterable[Verdict],
        ctx: TitleContext,
        aired: frozenset[int],
        replacing: frozenset[int],
        now: datetime,
    ) -> None:
        """Where a person asked for another copy of files there, have the best of *tried* that only
        want of room keeps out wait for that, as a copy they picked does. Never one that may be
        another title's, nor one that holds more than they asked about, nor in place of a file
        marked for replacement: no title goes for that."""
        unit = ctx.unit
        theirs = replacing & state.asked_items(conn, unit.kind, unit.title_id, unit.season)
        theirs &= ctx.standings.keys()
        if not theirs or engine_mode() != "on":
            return
        free = free_bytes_for(conn, unit)
        found = (
            v.candidate
            for v in tried
            if theirs.issuperset(_slots(v.candidate, ctx))
            and not has_room(free, v.candidate.size_bytes)
            and not unsure(v.candidate, ctx)
            and self._may_take(conn, v, ctx, aired, replacing, any_size=True)
        )
        for pick in rank(found, ctx, now=now):
            # Refused while another for the same is on its way or waits.
            with contextlib.suppress(GrabRefused):
                wishes.keep(conn, unit, pick, now, picked=False)

    def _grab(
        self,
        ranked: list[Candidate],
        ctx: TitleContext,
        reason: str,
        requested_by: int | None,
        *,
        asked: bool,
        chosen: frozenset[int],
        sooner: frozenset[EpisodeRef] = frozenset(),
        since: str | None = None,
        next_copy: bool = False,
        kept: bool = False,
    ) -> str:
        """Grab the best set; a pick that is gone, refused or cannot be fetched now gives way to
        the next best for what it held. A press stops starting grabs after ``GRAB_BUDGET_S``.
        A pick takes the place of any file there is for what it holds.

        While enough of the title is on its way, only what a person asked for goes: a pressed
        episode, another copy, or the *next_copy* of one that failed. The rest is queued to
        wait its turn, in the place of the search made at *since*. Where none of those asked for
        can be sent though something is sent or waits, a search for them follows: the outcome says
        so for picks *kept* from an earlier one.

        When *asked*, a pick is the person's only if it brings something missing or something of
        *chosen*, what they want another copy of: not the upgrades found beside those."""
        origin = _ORIGINS.get(reason, "backlog")
        ends = self._clock() + timedelta(seconds=GRAB_BUDGET_S) if reason == "press" else None
        grabbed = 0
        unavailable = no_room = False
        free = free_bytes_for(self._connect(), ctx.unit)
        covered: set[int] = set()
        soon = {e.id for e in ctx.episodes if EpisodeRef(e.season, e.number) in sooner} | chosen
        if next_copy:
            soon |= search_state.failed_items(self._connect(), ctx.unit)
        # Those of them this search is for that are not on their way already.
        owed = {
            s
            for s in soon - ctx.active
            if s in chosen or (s in ctx.wanted and s not in ctx.standings)
        }
        if ctx.unit.kind == "tv":
            owed &= {e.id for e in ctx.episodes if ctx.unit.season in (None, e.season)}
        else:
            owed &= {ctx.unit.title_id}
        full = queued = spent = False
        # The right copy of another show's file only takes what room is left.
        others = allowance.with_another_shows_file(
            self._connect(), {i for c in ranked for i in c.episode_ids}
        )
        spared = wishes.spared(self._connect(), ctx.unit.kind, ctx.unit.title_id)
        left = list(ranked)
        #: Packs held for the files they replace, though they also bring something missing, and
        #: upgrades of what those hold, which sent first would shut them out.
        held: list[Candidate] = []
        waiting: list[Candidate] = []
        only_way = False
        while True:
            free_of = (uncovered(c, covered, ctx) for c in left)
            picks = best_set(
                [c for c in free_of if c and (not queued or _goes_ahead(c, ctx, soon))], ctx
            )
            # What was asked for goes first, to its last copy, before any of the rest.
            picks = [c for c in picks if not soon.isdisjoint(_slots(c, ctx))] or picks
            # What a pack has to fill is known only once the other picks are sent, or are not.
            gaps = {_key(c) for c in left if fills_gaps(c, ctx)}
            picks = [c for c in picks if _key(c) not in gaps] or picks
            if not picks:
                if not held:
                    break
                # Nothing else brought what the packs have missing: they are tried again as the
                # only way, and after them the upgrades that waited, for what is left.
                left, held, waiting, only_way = held + waiting, [], [], True
                continue
            tried = {_key(p) for p in picks}
            left = [c for c in left if _key(c) not in tried]
            for pick in sorted(picks, key=lambda c: others.issuperset(_slots(c, ctx))):
                if queued and not _goes_ahead(pick, ctx, soon):
                    continue
                if ends is not None and self._clock() >= ends:
                    logger.info("the press ran out of time before %s; queued a retry", pick.name)
                    job_id = self._queue_retry(
                        ctx.unit, self._clock(), frozenset(), asked=asked, rest=True
                    )
                    self._start_now(job_id)  # the person waits for it as for the press
                    return "grabbed" if grabbed else "out_of_time"
                slots = _slots(pick, ctx)
                if pick.season_pack and _on_its_way(self._connect(), ctx.unit, pick) is not None:
                    if self._add_to_download(pick, ctx.unit, slots):
                        grabbed += 1
                        covered.update(slots)
                    continue
                if not has_room(free, pick.size_bytes):
                    logger.info("%s was not taken: the picks before it leave no room", pick.name)
                    continue
                missing = any(s not in ctx.standings for s in slots)
                if not (only_way or missing) and any(
                    set(slots) & set(_slots(h, ctx)) for h in held
                ):
                    waiting.append(pick)
                    continue
                person = asked or ctx.unit in self._pressed  # pressed while this search ran
                if (
                    person
                    and missing
                    and not only_way
                    and any(s in ctx.standings and s not in chosen for s in slots)
                ):
                    # Nobody asked for the files beside what is missing: only for want of better.
                    held.append(pick)
                    continue
                theirs = person and (missing or not chosen.isdisjoint(slots))
                offered: Candidate | None = pick
                if not theirs:
                    indexers = {s.id: s for s in self._indexers}
                    conn, today = self._connect(), self._status.today()
                    offered = within_share(conn, pick, ctx, indexers, today)
                if offered is None:
                    logger.info("%s waits: every indexer offering it is at its share", pick.name)
                    if asked:
                        unavailable = True
                    else:
                        spent = True
                    continue
                try:
                    self._grabber.grab(
                        Verdict(offered),
                        ctx,
                        origin="backlog" if origin == "press" and not theirs else origin,
                        replace_existing=any(s in ctx.standings for s in slots),
                        requested_by=requested_by,
                        asked=theirs,
                        only_way=only_way and missing,
                        spared=spares_titles(pick, ctx)
                        or any(_key(c) in spared for c in (pick, *pick.fallbacks)),
                        still_wanted=few.gate(
                            ctx.unit,
                            partial(still_wanted, ctx=ctx, slots=slots, now=self._clock()),
                            ahead=_goes_ahead(pick, ctx, soon),
                        ),
                    )
                except HeldBack as exc:
                    logger.info("%s was not taken: %s", pick.name, exc)
                    if missing and not only_way:
                        held.append(pick)
                    # The right copy of another show's file: its row says that it waits for room.
                    elif missing and exc.for_room:
                        no_room = True
                    continue
                except (GrabRefused, ReleaseGone) as exc:
                    logger.info("%s was not taken: %s", pick.name, exc)
                    continue
                except Evicted:
                    return "grabbed" if grabbed else "grab_evicted"
                except LibraryAway as exc:
                    logger.info("%s was not taken: %s", pick.name, exc)
                    if not grabbed:
                        return "library_away"
                    self._queue_rest(ctx.unit, reason, requested_by, asked=asked, since=since)
                    return "grabbed"
                except few.FewFirst:
                    if reason == "cutoff":  # a better copy never stands in line
                        return "grabbed" if grabbed else search_state.HELD_BACK
                    full = True
                    # Only what is missing is waited for: a better copy, by the sweep's turn.
                    if missing and self._queue_in_line(
                        ctx.unit, reason, requested_by, asked=person, since=since
                    ):
                        queued = True
                    continue
                except WaitingFull as exc:
                    logger.warning("grabbing %s: %s", pick.name, exc)
                    if not grabbed:
                        return "client_busy"
                    # Ending as this one could not, the search for the rest says what it waits for.
                    self._queue_rest(ctx.unit, reason, requested_by, asked=asked, since=since)
                    return "grabbed"
                except EngineUnavailable as exc:
                    logger.warning("grabbing %s: %s", pick.name, exc)
                    unavailable = True
                    continue
                grabbed += 1
                covered.update(slots)
                if free is not None:
                    free -= pick.size_bytes
        unsent = bool(owed) and owed.isdisjoint(covered)
        if grabbed:
            return "none_taken" if kept and unsent else "grabbed"
        if unavailable:
            return "not_fetched"
        if no_room:
            return search_state.NO_SPACE
        if queued:
            # With something asked for among it and none of that sent, a search for it follows.
            return "none_taken" if unsent else search_state.IN_LINE
        if spent:  # held back on purpose: it waits for a day with a download to spare
            if reason == "cutoff":
                return search_state.HELD_BACK
            self._queue_rest(ctx.unit, reason, requested_by, asked=asked, since=since)
            return search_state.DAILY_LIMIT
        return search_state.HELD_BACK if full else "grab_failed"

    def _add_to_download(self, pack: Candidate, unit: Unit, slots: Sequence[int]) -> bool:
        """Have the download *pack* is coming by bring *slots* too."""
        conn = self._connect()
        try:
            with state.own_transaction(conn):
                coming = _on_its_way(conn, unit, pack)
                if coming is None:
                    return False
                conn.executemany(
                    "INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)",
                    [(coming, slot) for slot in slots],
                )
        except sqlite3.IntegrityError:
            return False  # another download holds one of them by now
        return True

    def retry_next(
        self, unit: Unit, replacing: frozenset[int] = frozenset(), *, asked: bool = True
    ) -> str:
        """Grab the next release for *unit*, whose download failed, from what searches found in
        the last ``CANDIDATES_KEPT``, each judged again now (the failed one is blocklisted by
        then); when none is taken, queue a retry search. Returns how it ended.

        *replacing* holds the episode ids (or the movie id) of a download that was replacing
        files, and so does the next: for those a release no better than the file is taken too,
        unless its quality is lower. *asked* says a person asked for another copy; without it the
        download failed by itself, and counts as a person's, its search starting at once, only
        when they had asked for that download."""
        conn = self._connect()
        theirs = state.asked_items(conn, unit.kind, unit.title_id, unit.season)
        asked, chosen = asked or bool(theirs), replacing | theirs
        now = self._clock()
        hits = self._kept_hits(unit, now)
        outcome = "none_kept"
        if hits:
            outcome = self._retry(
                conn, unit, hits, now,
                replacing=replacing, asked=asked, chosen=chosen, next_copy=True,
            )  # fmt: skip
            if outcome == "grabbed":
                return outcome
        job_id = self._queue_retry(unit, now, replacing, asked=asked)
        if asked:
            self._start_now(job_id)
        return outcome

    def retry_later(
        self,
        unit: Unit,
        replacing: frozenset[int] = frozenset(),
        *,
        first: Callable[[sqlite3.Connection], object] | None = None,
    ) -> None:
        """A person wants another copy of *unit*: queue a search that tries what earlier
        searches kept before it asks the indexers, and start it at once. The caller waits
        for neither, since judging a long show's releases and fetching one take seconds.
        *first* runs before the search, on its thread."""
        self._count_anew(unit)
        job_id = self._queue_retry(
            unit, self._clock(), replacing, asked=True, kept_first=True, first=first
        )
        self._start_now(job_id)

    def _queue_retry(
        self,
        unit: Unit,
        now: datetime,
        replacing: frozenset[int],
        *,
        asked: bool,
        kept_first: bool = False,
        rest: bool = False,
        first: Callable[[sqlite3.Connection], object] | None = None,
    ) -> int:
        conn = self._connect()
        # Held over the queueing too, so whoever claims the job finds what goes with it.
        with self._asked_lock:
            job_id = search_state.enqueue(conn, unit, "retry", now.isoformat())
            self._retried.setdefault(job_id, now.isoformat())
            if asked:
                self._asked_jobs.add(job_id)
            if kept_first:
                self._kept_first.add(job_id)
            if rest:
                self._rest_jobs.add(job_id)
            else:
                self._next_jobs.add(job_id)
            if first is not None:
                self._first[job_id] = first
            if replacing:
                self._replacing_jobs[job_id] = replacing | self._replacing_jobs.get(
                    job_id, frozenset()
                )
        return job_id

    def _queue_rest(
        self,
        unit: Unit,
        reason: str,
        requested_by: int | None,
        *,
        asked: bool,
        since: str | None,
    ) -> None:
        """Queue again, for the same reason and as of *since*, a search that could send only some
        of its picks."""
        at = since or self._clock().isoformat()
        with self._asked_lock:
            job_id = search_state.enqueue(
                self._connect(), unit, reason, at, requested_by=requested_by
            )
            if asked:
                self._asked_jobs.add(job_id)

    def _queue_in_line(
        self,
        unit: Unit,
        reason: str,
        requested_by: int | None,
        *,
        asked: bool,
        since: str | None,
    ) -> bool:
        """Queue what a title's downloads under way keep waiting, to be tried from what was
        found before the indexers are asked again; False for a season that gave up, of which
        nothing waits in line."""
        conn = self._connect()
        if search_state.gave_up_at(conn, unit) is not None:
            return False
        # A person's is stored as a press, so that a restart leaves it theirs. In the place of the
        # search that found it, so that the first season comes whole before the next.
        if asked:
            reason = "press"
        elif reason != "new_episode":
            reason = "backlog"
        at = since or search_state.asked_at(conn, unit)
        with self._asked_lock:
            job_id = search_state.enqueue(conn, unit, reason, at, requested_by=requested_by)
            self._kept_first.add(job_id)
        search_state.mark_in_line(conn, [job_id])
        return True

    def _retry(
        self,
        conn: sqlite3.Connection,
        unit: Unit,
        hits: list[SearchHit],
        now: datetime,
        *,
        replacing: frozenset[int],
        asked: bool,
        chosen: frozenset[int],
        sooner: frozenset[EpisodeRef] = frozenset(),
        reason: str = "retry",
        requested_by: int | None = None,
        since: str | None = None,
        next_copy: bool = False,
    ) -> str:
        try:
            ctx = load_context(conn, unit, now)
        except UnknownTitle:
            return "unknown_title"
        except NoProfile:
            return "no_profile"
        replacing |= state.another_copy_of(conn, unit.kind, unit.title_id, chosen)
        if replacing:
            # A replacement is never the release the files there came from.
            there = _file_sources(conn, unit)
            hits = [h for h in hits if _hit_key(h) not in there]
        aired = aired_ids(conn, unit, now)
        hits = _of_its_season(hits, ctx)
        judged = self._judge(conn, hits, ctx, aired, fills=True, replacing=replacing)
        verdicts = _for_what_is_missing(judged, ctx)
        stopped = state.given_up_items(conn, unit.kind, unit.title_id)
        enough = allowance.failed_enough(conn, unit) if asked else frozenset()
        tried = _still_tried(verdicts, ctx, stopped, enough)
        tried = self._past_stopped(conn, tried, ctx, aired, replacing, chosen)
        ranked = rank(
            (v.candidate for v in tried if self._may_take(conn, v, ctx, aired, replacing)),
            ctx,
            now=now,
        )
        if not ranked:
            return _none_taken(conn, ctx, verdicts, tried)
        ended = self._grab(
            ranked, ctx, reason, requested_by,
            asked=asked, chosen=chosen, sooner=sooner, since=since, next_copy=next_copy, kept=True,
        )  # fmt: skip
        if ended == "grabbed":  # else a search follows, which may find one that fits
            self._keep_another(conn, tried, ctx, aired, replacing, now)
        return ended

    def _past_stopped(
        self,
        conn: sqlite3.Connection,
        tried: list[Verdict],
        ctx: TitleContext,
        aired: frozenset[int],
        replacing: frozenset[int],
        chosen: frozenset[int],
    ) -> list[Verdict]:
        """Those of *tried* without what holds an episode, or the film, a person stopped and has
        not asked for since; but a release, a pack say, that brings something missing no other
        would stays."""
        stopped = search_state.stopped_items(conn, ctx.unit) - chosen
        if not stopped:
            return tried
        brought = stopped.union(ctx.standings)
        for v in tried:
            slots = _slots(v.candidate, ctx)
            if stopped.isdisjoint(slots) and self._may_take(conn, v, ctx, aired, replacing):
                brought = brought.union(slots)
        return [
            v
            for v in tried
            if stopped.isdisjoint(_slots(v.candidate, ctx))
            or not brought.issuperset(_slots(v.candidate, ctx))
        ]

    def _may_take(
        self,
        conn: sqlite3.Connection,
        verdict: Verdict,
        ctx: TitleContext,
        aired: frozenset[int],
        replacing: frozenset[int],
        *,
        any_size: bool = False,
    ) -> bool:
        """Whether the engine grabs the verdict's release: by the normal rules, where the
        files of *replacing* count as absent unless the release is a step down from them:
        a lower quality, the same with a lower revision or a language that suits less, or one that gives up
        the preferred language. A file whose quality cannot be ranked stays, and so does any a
        release in doubt would replace: a person who wants another copy has not said that this one
        is the title's. With *any_size* none is refused for want of room."""
        if all(any_size and r.reason is Reason.NO_SPACE for r in verdict.rejections):
            return True
        candidate = verdict.candidate
        if in_doubt(candidate, ctx):
            return False
        # Only a file the release would take the place of can change the verdict, and only
        # what the files refuse, so the blocklist is not asked again.
        if not replacing & set(_slots(candidate, ctx)) or any(
            r.reason in _SHUNNED for r in verdict.rejections
        ):
            return False
        offered = ctx.merged.rank(candidate.quality)
        languages = list(candidate.languages)
        score = ctx.merged.language_score(languages, ctx.original_language)
        heard = (
            ctx.merged.sound(languages, ctx.original_language),
            ctx.merged.is_third(languages, ctx.original_language),
        )
        kept = {}
        for slot, file in ctx.standings.items():
            there = None if file.quality == UNKNOWN else ctx.merged.rank(file.quality)
            if (
                slot not in replacing
                or offered is None
                or there is None
                or offered < there
                or gives_up_language(file, score)
                or (offered == there and (candidate.revision < file.revision or heard > file.heard))
            ):
                kept[slot] = file
        if len(kept) == len(ctx.standings):
            return False
        ctx = replace(ctx, standings=kept)
        free = None if any_size else free_bytes_for(conn, ctx.unit)
        judged = evaluate(candidate, ctx, blocklisted=False, free_bytes=free)
        return judged.accepted and not holds_unaired(ctx.unit, candidate, aired)

    def _keep(self, unit: Unit, hits: list[SearchHit], now: datetime) -> None:
        """Keep what a search found for its title, each release once: its latest finding."""
        key = (unit.kind, unit.title_id)
        latest: dict[tuple[int, str], SearchHit] = {}
        for hit in hits:
            latest.setdefault(_hit_key(hit), hit)
        with self._kept_lock:
            fresh = [
                (when, [h for h in kept if _hit_key(h) not in latest])
                for when, kept in self._kept.pop(key, [])
                if now - when < CANDIDATES_KEPT
            ]
            self._kept[key] = [*(k for k in fresh if k[1]), (now, list(latest.values()))]
            total = sum(len(hits) for kept in self._kept.values() for _, hits in kept)
            # Oldest title first; the title just kept is last and always stays.
            while len(self._kept) > 1:
                oldest = next(iter(self._kept.values()))
                expired = now - oldest[-1][0] >= CANDIDATES_KEPT
                if not (expired or len(self._kept) > KEPT_TITLES or total > KEPT_HITS):
                    break
                gone, dropped = self._kept.popitem(last=False)
                self._looks.pop(gone, None)
                total -= sum(len(hits) for _, hits in dropped)

    def _drop_expired(self) -> None:
        now = self._clock()
        with self._kept_lock:
            for key, kept in list(self._kept.items()):
                fresh = [k for k in kept if now - k[0] < CANDIDATES_KEPT]
                if fresh:
                    self._kept[key] = fresh
                else:
                    del self._kept[key]
            for key, looks in list(self._looks.items()):
                recent = {part: k for part, k in looks.items() if now - k.at < LOOK_KEPT}
                if recent:
                    self._looks[key] = recent
                else:
                    del self._looks[key]

    def _kept_hits(self, unit: Unit, now: datetime) -> list[SearchHit]:
        with self._kept_lock:
            kept = self._kept.get((unit.kind, unit.title_id), [])
            return [h for when, hits in kept if now - when < CANDIDATES_KEPT for h in hits]

    # --- A release a person picked --------------------------------------------

    def verdict_for(
        self,
        release: Release,
        *,
        replace_existing: bool = False,
        posts: Collection[tuple[int, str]] = (),
        by_hand: bool = False,
    ) -> tuple[Verdict, TitleContext]:
        """*release* judged now for its title, and the context it was judged in, as a grab of
        it takes them. It is found among what searches kept, else looked for again, in every way
        it can have been found. Without
        *replace_existing* it holds only the episodes with no file, when it has any of them:
        the grab fills those and leaves the files there alone. Its other posts follow it, for when
        one is gone: *posts* are those known of it, as (indexer id, guid), any of which will do.
        What a copy chosen by hand waits for counts as on its way, unless this one is chosen
        *by_hand* too; a pack so chosen holds only the episodes *release* names.

        Raises ``UnknownTitle`` when the title is not tracked, ``ReleaseGone`` when no indexer
        offers the release, and ``EngineUnavailable`` when none answered, or not its own.
        """
        if engine_mode() == "off" or self._pool is None:
            raise EngineUnavailable("the engine is off")
        conn = self._connect()
        now = self._clock()
        seasons = sorted({e.season for e in release.episodes})
        unit = unit_for(conn, release.key, seasons[0] if len(seasons) == 1 else None)
        try:
            ctx = load_context(conn, unit, now, holds_waiting=False)
        except NoProfile as exc:
            raise EngineUnavailable(str(exc)) from exc
        wanted = frozenset(posts or [(release.indexer_id, release.guid)])
        if not any(_hit_key(h) in wanted for h in self._kept_hits(unit, now)):
            if unit.kind == "movie":
                requests = [movie_query(ctx)]
                episodes: list[Episode] = []
            else:
                held = set(release.episodes)
                episodes = [e for e in ctx.episodes if EpisodeRef(e.season, e.number) in held]
                requests = episode_queries(ctx, episodes) or season_queries(ctx, ctx.episodes)
            if not self._find(conn, ctx, requests, episodes, wanted, now):
                raise ReleaseGone(f"{release.name} is no longer offered")
        # A person's pick may be for what is not wanted; eviction and downloads under way
        # still count.
        slots = [e.id for e in ctx.episodes] if unit.kind == "tv" else [unit.title_id]
        picked = replace(ctx, wanted=frozenset(slots), awaiting_xem=frozenset())
        waiting: frozenset[int] = frozenset()
        if not by_hand:
            theirs = (
                one.slots
                for one in state.waiting_choices(conn, now).values()
                if one.by_hand and (one.kind, one.title_id) == (unit.kind, unit.title_id)
            )
            waiting = frozenset().union(*theirs) - ctx.active
            picked = replace(picked, active=picked.active | waiting)
        candidate = self._with_twins(conn, picked, wanted, now)
        if by_hand and candidate.season_pack and release.episodes:
            numbered = {EpisodeRef(e.season, e.number): e.id for e in ctx.episodes}
            named = {numbered.get(e) for e in release.episodes}
            its_own = tuple(i for i in candidate.episode_ids if i in named)
            candidate = replace(candidate, episode_ids=its_own)
        empty = tuple(i for i in candidate.episode_ids if i not in ctx.standings)
        if unit.kind == "tv" and not replace_existing and empty:
            candidate = replace(candidate, episode_ids=empty)
        aired = aired_ids(conn, unit, now)
        bad = failures.bad_uploads(conn, unit.kind, unit.title_id)
        free = free_bytes_for(conn, unit)
        verdict = self._verdict(conn, candidate, picked, aired, free, bad, every=True)
        its = set(_slots(candidate, picked))
        if its & waiting and not its & ctx.active:
            why = "another copy was chosen for it and waits for room"
            said = tuple(
                replace(r, reason=Reason.CHOICE_WAITS, text=why) if r.reason is Reason.QUEUED else r
                for r in verdict.rejections
            )
            verdict = replace(verdict, rejections=said)
        return verdict, ctx

    def _with_twins(
        self,
        conn: sqlite3.Connection,
        ctx: TitleContext,
        wanted: Collection[tuple[int, str]],
        now: datetime,
    ) -> Candidate:
        """The release of the posts *wanted*, of which a search kept one, with its other posts that
        may still be had as fallbacks."""
        hits = {_hit_key(h): h for h in self._kept_hits(ctx.unit, now)}
        name = name_key(next(h.item.title for key, h in hits.items() if key in wanted))
        posts = [
            build_candidate(h.item, ctx, indexer_priority=h.priority)
            for h in hits.values()
            if name_key(h.item.title) == name
        ]
        bad = failures.bad_uploads(conn, ctx.unit.kind, ctx.unit.title_id)
        posts.sort(key=lambda c: failures.is_blocked(conn, ctx, c, bad))
        lead = next(c for c in posts if _key(c) in wanted)
        fit = [c for c in posts if c is not lead and not failures.is_blocked(conn, ctx, c, bad)]
        same = next(
            g for g in merge_twins([lead, *fit]) if _key(lead) in map(_key, (g, *g.fallbacks))
        )
        rest = (replace(c, fallbacks=()) for c in (same, *same.fallbacks) if _key(c) != _key(lead))
        return replace(lead, fallbacks=tuple(rest))

    def _find(
        self,
        conn: sqlite3.Connection,
        ctx: TitleContext,
        requests: list[SearchRequest],
        episodes: Sequence[Episode],
        wanted: Collection[tuple[int, str]],
        now: datetime,
    ) -> bool:
        """Whether an indexer offers any of the posts *wanted*, asked for by *requests* and then by
        every way it can have been found; what is found is kept. Raises EngineUnavailable where one
        that had it does not answer."""
        found = self._answered(requests)
        slots = frozenset(e.id for e in episodes) or frozenset({ctx.unit.title_id})
        found, more = self._look_further(
            conn, found, ctx, frozenset(), episodes, replacing=slots, asked=True, roomy=slots,
            wanted=wanted,
        )  # fmt: skip
        self._settle(found.rests)
        self._keep(ctx.unit, found.hits, now)
        there = any(_hit_key(h) in wanted for h in found.hits)
        again = yearless_movie_query(ctx) if ctx.unit.kind == "movie" else None
        if not there and again is not None:
            others = self._answered([again]).hits
            self._keep(ctx.unit, others, now)
            there = any(_hit_key(h) in wanted for h in others)
        if not there and (more or not {indexer for indexer, _ in wanted} <= found.heard):
            raise EngineUnavailable("the indexer that has it did not answer")
        return there

    def take_chosen(self, wish: Wish) -> None:
        """Fetch the copy a person chose that waited for room, as there is some now. One that
        cannot be fetched just now is tried again later, and one that cannot be had is told as a
        download that failed."""
        conn, now, chosen = self._connect(), self._clock(), wish.chosen
        assert chosen is not None  # only such a one is taken by itself
        try:
            verdict, ctx = self.verdict_for(
                chosen.release, replace_existing=chosen.replaces, posts=chosen.posts,
                by_hand=chosen.by_hand,
            )  # fmt: skip
            self._grabber.grab(
                verdict, ctx, origin="press", replace_existing=chosen.replaces, pressed=True,
                picked=chosen.picked, spared=wish.spared, by_hand=chosen.by_hand, ref=wish.ref,
            )  # fmt: skip
        except (LacksRoom, HeldBack):
            return  # another took the room meanwhile
        except EngineUnavailable as exc:
            logger.info("%s is tried again later: %s", chosen.release.name, exc)
            wishes.put_off(conn, wish.ref, now)
        except (Evicted, GrabRefused, ReleaseGone, UnknownTitle) as exc:
            logger.info("%s was not taken: %s", chosen.release.name, exc)
            said = "It could no longer be had"
            wishes.end(conn, wish.ref, now, str(exc), stopped=False, said=said)
        except Exception:
            # rationale: the others that wait, and the searches after them, are still to be made
            logger.exception("%s could not be fetched", chosen.release.name)
            wishes.put_off(conn, wish.ref, now)
        else:
            wishes.is_sent(conn, wish.ref)

    # --- Searches that only look --------------------------------------------

    def search_releases(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> tuple[Release, ...]:
        """What the indexers offer, as ``offers`` finds it, each with what the engine says of
        it now, want of room among it."""
        return self._offered(key, season, episode, self._asked(key, season, episode)).releases

    def offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers:
        """What ``Engine.offers`` answers."""
        asked = self._asked(key, season, episode)
        return self._with_room(key, asked, self._offered(key, season, episode, asked, by_hand=True))

    def known_offers(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> Offers | None:
        """What ``Engine.known_offers`` answers."""
        asked = self._asked(key, season, episode)
        if not asked.requests:
            return Offers()
        with self._kept_lock:
            looks = self._looks.get((asked.ctx.unit.kind, asked.ctx.unit.title_id), {})
            look = looks.get((season, episode))
        if look is None or asked.now - look.at >= LOOK_KEPT:
            return None
        # One that may still answer could have more; one used up for the day has no more to say.
        silent = [slot for slot in self._searching() if slot.id not in look.heard]
        if not all(map(self._used_up, silent)):
            return None
        unheard = tuple(Unheard(slot.name, "day_used") for slot in silent)
        offers = self._judged(key, season, episode, asked, look.hits, unheard, by_hand=True)
        return self._with_room(key, asked, offers)

    @contextlib.contextmanager
    def forgets_a_look_past(self, key: TitleKey) -> Iterator[None]:
        """Where a copy listed turns out to be gone, the next look at the title's asks anew."""
        try:
            yield
        except (ReleaseGone, SearchAgain):
            unit = unit_for(self._connect(), key, None)
            with self._kept_lock:
                self._looks.pop((unit.kind, unit.title_id), None)
            raise

    def _with_room(self, key: TitleKey, asked: _Asked, offers: Offers) -> Offers:
        """*offers* with those that only lack room told as waiting for it, or as never getting it."""
        conn, ctx = asked.conn, asked.ctx
        lacking = [
            r for r in offers.releases if any(x.reason is Reason.NO_SPACE for x in r.rejections)
        ]
        if not lacking:
            return offers
        free = free_bytes_for(conn, ctx.unit)
        most = allowance.room_after_removals(conn, ctx.unit, key)
        told: dict[Release, Release] = {}
        for release in lacking:
            said = tuple(r for r in release.rejections if r.reason is not Reason.NO_SPACE)
            waits = False
            if not has_room(free, release.size_bytes):
                its = [
                    e.id for e in ctx.episodes if EpisodeRef(e.season, e.number) in release.takes
                ]
                if release.size_bytes > most(its if ctx.unit.kind == "tv" else [ctx.unit.title_id]):
                    why = "no room can be made for it"
                    said = (*said, Rejection(RejectionKind.ROOM, why, Reason.NO_ROOM))
                else:
                    waits = all(r.reason in HOME_RULES for r in said)
            told[release] = replace(release, rejections=said, waits_for_room=waits)
        return replace(offers, releases=tuple(told.get(r, r) for r in offers.releases))

    def chosen_copy(
        self, key: TitleKey, wanted: str, season: int | None, episode: int | None
    ) -> ToTake:
        """The copy whose ``Release.id`` is *wanted* among what searches kept, for what was asked
        of the title. Raises ``SearchAgain``."""
        if episode is not None and season is None:
            raise ValueError("an episode needs its season")
        conn, now, ctx = self._looking(key, season)
        kept = self._kept_hits(ctx.unit, now)
        hit = next((h for h in kept if copy_id(*_hit_key(h)) == wanted), None)
        if hit is None:
            raise SearchAgain
        candidate = build_candidate(hit.item, ctx, indexer_priority=hit.priority)
        numbers = {e.id: e for e in ctx.episodes}
        its = [e for e in ctx.episodes if season is None or e.season == season]
        if episode is not None and not any(e.number == episode for e in its):
            raise ValueError(f"{key} has no episode {episode} in season {season}")
        live = load_context(conn, ctx.unit, now, holds_waiting=False)
        aired = aired_ids(conn, ctx.unit, now)
        bad = failures.bad_uploads(conn, ctx.unit.kind, ctx.unit.title_id)
        verdict = self._verdict(conn, candidate, ctx, aired, None, bad, every=True)
        if ctx.unit.kind == "tv" and not any(
            e.id in candidate.episode_ids and episode in (None, e.number) for e in its
        ):
            raise SearchAgain
        candidate, asked, free, nothing = _taking(verdict, ctx, live, season, episode)
        release = self._release(key, candidate, (_NOTHING_NEW,) if nothing else (), numbers, now)
        release = _with_takes(release, candidate, ctx, free)
        replaces = any(slot in ctx.standings for slot in _slots(candidate, ctx))
        return ToTake(release, ctx.unit, asked, free, replaces)

    def _asked(self, key: TitleKey, season: int | None, episode: int | None) -> _Asked:
        if episode is not None and season is None:
            raise ValueError("an episode needs its season")
        conn, now, ctx = self._looking(key, season)
        aired = aired_ids(conn, ctx.unit, now)
        episodes = [e for e in ctx.episodes if season is None or e.season == season]
        if episode is not None:
            episodes = [e for e in episodes if e.number == episode]
            if not episodes:
                raise ValueError(f"{key} has no episode {episode} in season {season}")
        if ctx.unit.kind == "movie":
            requests = [movie_query(ctx)]
        elif episode is not None:
            requests = episode_queries(ctx, episodes)
        else:
            requests = season_queries(ctx, episodes)
        return _Asked(conn, now, ctx, aired, episodes, requests)

    def _offered(
        self,
        key: TitleKey,
        season: int | None,
        episode: int | None,
        asked: _Asked,
        *,
        by_hand: bool = False,
    ) -> Offers:
        """What the indexers offer now for what was *asked*, as ``_judged`` has it, and which
        indexers have not been heard in full. It is remembered for ``known_offers``."""
        conn, now, ctx, aired, episodes, requests = asked
        if not requests:
            return Offers()
        found = self._answered(requests)
        found, _ = self._look_further(
            conn, found, ctx, aired, [e for e in episodes if e.id in aired], asked=True
        )
        self._settle(found.rests)
        hits, heard = found.hits, found.heard
        if again := self._beside_its_year(conn, hits, ctx, aired):
            second = self._answered([again])
            hits, heard = [*hits, *second.hits], heard & second.heard
        self._keep(ctx.unit, hits, now)
        unheard = tuple(
            Unheard(
                slot.name,
                "day_used" if slot.id in found.limited or self._used_up(slot) else "no_answer",
            )
            for slot in self._searching()
            if slot.id not in heard
        )
        with self._kept_lock:
            looks = self._looks.setdefault((ctx.unit.kind, ctx.unit.title_id), {})
            looks[season, episode] = _Look(now, hits, heard)
        return self._judged(key, season, episode, asked, hits, unheard, by_hand=by_hand)

    def _judged(
        self,
        key: TitleKey,
        season: int | None,
        episode: int | None,
        asked: _Asked,
        hits: list[SearchHit],
        unheard: tuple[Unheard, ...],
        *,
        by_hand: bool,
    ) -> Offers:
        """Of *hits*, what the engine would take first, best first, then the rest with every
        rejection. Eviction, wanting and downloads under way are left to ``grab``, as the contract
        has it. Only a list to choose from *by_hand* says of a pack that it would bring nothing:
        whoever asks for another language wants the files it has."""
        conn, now, ctx, aired, episodes, _ = asked
        verdicts = [
            v
            for v in self._judge(conn, hits, ctx, aired, every=True)
            if not any(r.reason in _NOT_THIS_TITLE for r in v.rejections)
            and (episode is None or episodes[0].id in v.candidate.episode_ids)
        ]
        missing = {e.id for e in episodes if e.id in aired and e.id not in ctx.standings}
        verdicts = [_filling(v, missing) for v in verdicts]
        by_key = {_key(v.candidate): v for v in verdicts}
        listed = [
            *rank((v.candidate for v in verdicts if v.accepted), ctx, now=now),
            *rank((v.candidate for v in verdicts if not v.accepted), ctx, now=now),
        ]
        numbers = {e.id: e for e in ctx.episodes}
        # Once for all the copies: there may be hundreds.
        live = load_context(conn, ctx.unit, now, holds_waiting=False)
        releases = []
        for c in listed:
            verdict = by_key[_key(c)]
            taken, _, free, nothing = _taking(verdict, ctx, live, season, episode)
            said = (
                (*verdict.rejections, _NOTHING_NEW) if nothing and by_hand else verdict.rejections
            )
            release = self._release(key, c, said, numbers, now)
            releases.append(_with_takes(release, taken, ctx, free))
        return Offers(tuple(releases), unheard)

    def _beside_its_year(
        self,
        conn: sqlite3.Connection,
        hits: list[SearchHit],
        ctx: TitleContext,
        aired: frozenset[int],
    ) -> SearchRequest | None:
        """The second ask for a film that may be posted a year off, when *hits* hold nothing to
        take: the year in the words leaves such a post out. None when there is none to make."""
        again = yearless_movie_query(ctx) if ctx.unit.kind == "movie" else None
        if again is None or any(v.accepted for v in self._judge(conn, hits, ctx, aired)):
            return None
        return again

    def can_redownload(self, key: TitleKey, season: int | None = None) -> bool:
        """Whether a search finds a release the engine would take for it, evicted or not, and
        with or without its file still there."""
        conn, now, ctx = self._looking(key, season)
        aired = aired_ids(conn, ctx.unit, now)
        if ctx.unit.kind == "movie":
            requests = [movie_query(ctx)]
        else:
            searched = [
                e for e in ctx.episodes if e.id in aired and (season is None or e.season == season)
            ]
            requests = season_queries(ctx, searched)
        if not requests:
            return False
        # Only an eviction asks this; where a person waits for a download, the room may be for it.
        hits = self._answered(requests, pressed=self._someone_waits(conn)).hits
        self._keep(ctx.unit, hits, now)
        # It is asked of titles on a full disk, which their going makes room on.
        verdicts = self._judge(conn, hits, ctx, aired, any_size=True)
        return any(_takeable(v, replace_existing=True) for v in verdicts)

    def _someone_waits(self, conn: sqlite3.Connection) -> bool:
        """Whether a download a person asked for is under way."""
        row = conn.execute(
            "SELECT 1 FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " AND i.active = 1 WHERE g.origin = 'press' OR g.asked = 1 LIMIT 1"
        ).fetchone()
        return row is not None

    def _looking(
        self, key: TitleKey, season: int | None
    ) -> tuple[sqlite3.Connection, datetime, TitleContext]:
        if engine_mode() == "off" or self._pool is None:
            raise EngineUnavailable("the engine is off")
        conn = self._connect()
        now = self._clock()
        try:
            ctx = load_context(conn, unit_for(conn, key, season), now)
        except NoProfile as exc:
            raise EngineUnavailable(str(exc)) from exc
        # Judged as if a person had just asked for all of it again: wanted, not evicted and
        # nothing on its way.
        slots = [e.id for e in ctx.episodes] if ctx.unit.kind == "tv" else [ctx.unit.title_id]
        return (
            conn,
            now,
            replace(
                ctx,
                wanted=frozenset(slots),
                evicted=frozenset(),
                active=frozenset(),
                awaiting_xem=frozenset(),
            ),
        )

    def _answered(self, requests: list[SearchRequest], *, pressed: bool = True) -> _Found:
        found = self._search(requests, pressed=pressed)
        if not found.answered:
            if pressed and self._limits_used_up():
                raise DailyLimitUsed
            raise EngineUnavailable("no indexer answered")
        return found

    def _release(
        self,
        key: TitleKey,
        c: Candidate,
        rejections: Iterable[Rejection],
        numbers: dict[int, Episode],
        now: datetime,
    ) -> Release:
        posted = datetime.fromisoformat(c.published_at) if c.published_at else None
        return Release(
            key=key,
            guid=c.guid,
            indexer_id=c.indexer_id,
            indexer=self._names.get(c.indexer_id, ""),
            name=c.name,
            quality=c.quality.name,
            size_bytes=c.size_bytes,
            age_days=max(0, (now - posted).days) if posted else 0,
            episodes=tuple(
                EpisodeRef(numbers[i].season, numbers[i].number)
                for i in c.episode_ids
                if i in numbers
            ),
            languages=c.languages,
            dolby_vision=c.dolby_vision,
            season_pack=c.season_pack,
            rejections=tuple(Rejection(r.kind, r.text, r.reason, r.own_short) for r in rejections),
            age_unknown=posted is None,
        )

    # --- Asking the indexers ------------------------------------------------

    def _search(
        self,
        requests: list[SearchRequest],
        *,
        pressed: bool,
        kept_out: frozenset[int] = frozenset(),
    ) -> _Found:
        """Every query on every indexer that may be asked, bar those of *kept_out*, all at once;
        what answered by the deadline."""
        if len(requests) > MAX_QUERIES:
            logger.warning("%d queries left out of a search", len(requests) - MAX_QUERIES)
            requests = requests[:MAX_QUERIES]
        slots = [s for s in self._indexers if s.id not in kept_out]
        calls = [(request, slot) for request in requests for slot in slots]
        ends = time.monotonic() + self._deadline_s
        result = self._send(calls, pressed=pressed, deadline_s=self._deadline_s)
        unsent = sum(o.error == UNSENT for o in result.outcomes)
        if unsent:
            logger.warning(
                "%d of %d indexer calls were not sent by the deadline",
                unsent,
                len(result.outcomes),
            )
        self._settle(result.outcomes)
        return _Found(
            hits=result.hits,
            answered=any(o.status == "ok" for o in result.outcomes),
            calls=calls,
            outcomes=result.outcomes,
            ends=ends,
            limited=kept_out | self._limited(calls, result.outcomes, pressed=pressed),
            read=_read(result.outcomes),
        )

    def _send(self, calls: list[SearchCall], *, pressed: bool, deadline_s: float) -> SearchResult:
        if self._pool is None:
            raise EngineUnavailable("the search runner is not started")
        return search_calls(
            calls,
            may_send=lambda slot: self._may_ask(slot, pressed=pressed),
            deadline_s=deadline_s,
            per_indexer_s=min(self._per_indexer_s, deadline_s),
        )

    def _look_further(
        self,
        conn: sqlite3.Connection,
        found: _Found,
        ctx: TitleContext,
        aired: frozenset[int],
        episodes: Sequence[Episode],
        *,
        asked: bool,
        replacing: frozenset[int] = frozenset(),
        searches: int = 0,
        parts: bool = False,
        backlog: bool = False,
        roomy: frozenset[int] = frozenset(),
        wanted: Collection[tuple[int, str]] = (),
    ) -> tuple[_Found, bool]:
        """*found* with what further queries bring for what has no file and no release to take
        yet: of *episodes*, or the film. Better copies of files there are not looked for further.

        A search a person waits for keeps to about its own time. With *parts* it stops as soon
        as there is anything to take, and the second value says whether there was more to ask. A
        release that may be another title's of the name is taken for want of a surer one: it is no
        reason to stop asking by the name.
        For any of *roomy*, found before and with room only now, every way is asked at once. Of the
        one release whose posts are *wanted* no other is taken for enough."""
        slots = {e.id for e in episodes} if ctx.unit.kind == "tv" else {ctx.unit.title_id}
        needed = {
            s
            for s in slots
            if s not in ctx.awaiting_xem and (s not in ctx.standings or s in replacing)
        }
        if not needed:
            return found, False
        turn = searches % FURTHER_EVERY
        if roomy := roomy & needed:
            needed = set(roomy)
        own = other = asked or bool(roomy)
        if not own:
            own, other = self._by_name(conn, ctx, episodes, turn, backlog=backlog)
        if not (own or other or searches <= 1 or turn == 1):
            return found, False
        there = _file_sources(conn, ctx.unit) if replacing else set()
        ends = max(found.ends, time.monotonic() + FURTHER_S)
        first = SearchResult(found.hits, found.outcomes)
        plan = Further(
            ctx, found.calls, first, turn=searches, names=own, other_names=other,
            most=MORE_FOR_ROOM if roomy else MAX_MORE,
        )  # fmt: skip
        fresh = found.hits
        doubtful = set[int]()

        def more() -> list[SearchCall]:
            return plan.calls(
                [e for e in episodes if e.id in needed - doubtful],
                [e for e in episodes if e.id in needed & doubtful],
            )

        while more():
            if wanted and any(_hit_key(h) in wanted for h in fresh):
                return found, False
            takes = set[int]()
            # A full disk is no reason to look for yet another copy.
            for v in [] if wanted else self._judge(conn, fresh, ctx, aired, any_size=True):
                if (
                    _key(v.candidate) not in there
                    and self._may_take(conn, v, ctx, aired, replacing)
                    and (parts or not self._deleted(conn, v.candidate, ctx))
                ):
                    # One of a failing group is taken only for want of another's.
                    ask_on = a_surer_may_come(v.candidate, ctx) or behind(v.candidate, ctx)
                    found_for = doubtful if ask_on else takes
                    found_for.update(_slots(v.candidate, ctx))
            needed -= takes
            calls = more() if needed else []
            if not calls or (parts and takes and not needed & doubtful):
                return found, bool(calls)
            time_left = ends - time.monotonic() if asked else self._deadline_s
            if time_left < 1:  # too short for an answer, and the query would still count
                return found, bool(wanted) or parts
            result = self._send(calls, pressed=asked, deadline_s=time_left)
            plan.heard(calls, result)
            fresh = result.hits
            # The first answers settled how the indexers are, bar one that now asks for a rest.
            rests = [o for o in result.outcomes if o.status == "rate_limited"]
            found = replace(
                found,
                hits=[*found.hits, *fresh],
                limited=found.limited | self._limited(calls, result.outcomes, pressed=asked),
                rests=(*found.rests, *rests),
                unheard=found.unheard | {o.indexer_id for o in result.outcomes if o.status != "ok"},
                read=found.read | _read(result.outcomes),
            )
        return found, False

    def _as_it_was_found(
        self,
        conn: sqlite3.Connection,
        job: sqlite3.Row,
        found: _Found,
        ctx: TitleContext,
        *,
        asked: bool,
        kept_out: frozenset[int],
    ) -> _Found:
        """*found* with what each query brings that once brought a release a person chose for the
        job's unit, where the search itself did not see that: by those alone can it tell. It asks
        ``AGAIN_MOST`` of them, of the one no search told of for longest first, and leaves the rest
        to the next searches: one that gets no answer comes again after the others."""
        resting = {
            o.indexer_id for o in (*found.outcomes, *found.rests) if o.status == "rate_limited"
        }
        slots = {s.id: s for s in self._searching() if s.id not in kept_out | resting}
        seen = {_hit_key(h) for h in found.hits}
        unseen = [one for one in _choices_for(conn, job) if seen.isdisjoint(one["copies"])]
        turns: list[tuple[str, dict[str, Any], list[tuple[int, str]]]] = []
        for one in unseen:
            tried = one.get("tried") or [{}] * len(one["copies"])
            left = [
                [(indexer, way) for way in ways if indexer in slots and way not in done]
                for (indexer, _), ways, done in zip(
                    one["copies"], _ways_to(one, ctx), tried, strict=True
                )
            ]
            # Of each post in turn, so that all are told of at one pace.
            its = [call for turn in zip_longest(*left) for call in turn if call]
            silent = {c: one.get("silent", {}).get(state.silent_key(*c), "") for c in its}
            its.sort(key=silent.__getitem__)
            turns.append((max([one.get("told") or "", *silent.values()]), one, its))
        turns.sort(key=itemgetter(0))
        wanted = dict.fromkeys(call for _, _, its in turns for call in its)
        order = [call for call in wanted if call not in found.read][:AGAIN_MOST]
        calls = [(SearchRequest.asking(way), slots[indexer]) for indexer, way in order]
        sent, mute = 0, set[tuple[int, str]]()
        for page in range(1, MAX_PAGES + 1):
            # One at least is read as far as any is, and its turn is then over.
            calls = [
                c
                for n, c in enumerate(calls)
                if (c[1].id, c[0].way) == order[0] or sent + n < AGAIN_MOST
            ]
            if not calls:
                break
            sent += len(calls)
            result = self._send(
                calls, pressed=asked, deadline_s=FURTHER_S if asked else self._deadline_s
            )
            answers = [
                (request, slot, o)
                for (request, slot), o in zip(calls, result.outcomes, strict=True)
                if o.status == "ok" and not o.hollow
            ]
            found = replace(
                found,
                hits=[*found.hits, *result.hits],
                limited=found.limited | self._limited(calls, result.outcomes, pressed=asked),
                rests=(*found.rests, *(o for o in result.outcomes if o.status == "rate_limited")),
                unheard=found.unheard | {o.indexer_id for o in result.outcomes if o.status != "ok"},
                read=found.read | _read(result.outcomes),
                followed=found.followed
                | {
                    (s.id, r.way)
                    for r, s, o in answers
                    if o.next_offset is None or page == MAX_PAGES
                }
                # An indexer may give fewer pages than it says there are.
                | {
                    (o.indexer_id, o.way)
                    for o in result.outcomes
                    if o.status == "ok" and o.hollow and page > 1
                },
            )
            mute |= {(s.id, r.way) for r, s in calls} - {(s.id, r.way) for r, s, _ in answers}
            calls = [
                (replace(r, offset=o.next_offset), s)
                for r, s, o in answers
                if o.next_offset is not None
            ]
        mute -= found.followed
        for _, one, its in turns:
            if none := [state.silent_key(*call) for call in its if call in mute]:
                state.note_silent(
                    conn, job["kind"], job["title_id"], one["copies"], none, self._clock()
                )
        return found

    def _by_name(
        self,
        conn: sqlite3.Connection,
        ctx: TitleContext,
        episodes: Sequence[Episode],
        turn: int,
        *,
        backlog: bool,
    ) -> tuple[bool, bool]:
        """Whether a search nobody waits for asks by the title's own name, and by its other one.

        The backlog asks by them in turns, never by both, so that new episodes keep their share
        of the day. A long backlog comes back to a title so seldom that its searches are
        forgotten before they count up to a turn: then it has one ``NAME_AGAIN`` after its last."""
        due = turn == 2
        if not backlog:
            return due, False
        last = search_state.last_by_name(conn, ctx.unit)
        now = self._clock()
        if not (due or last is None or now - last[0] >= NAME_AGAIN):
            return False, False
        # A first search only starts the count, after which the title's own name comes first.
        asks = due or last is not None
        other = last is not None and not last[1] and bool(other_name_queries(ctx, episodes))
        search_state.note_by_name(conn, ctx.unit, now.isoformat(), other=other or not asks)
        return asks and not other, other

    @staticmethod
    def _deleted(conn: sqlite3.Connection, candidate: Candidate, ctx: TitleContext) -> bool:
        """Whether a person deleted the release in the download client: only a press takes it."""
        unit = ctx.unit
        return failures.deleted_by_hand(conn, unit.kind, unit.title_id, candidate.name)

    def _used_up(self, slot: IndexerSlot, *, pressed: bool = True) -> bool:
        most, spent = _day_allows(self._connect(), self._status, slot, pressed=pressed)
        return spent or bool(
            self._status.used_up(slot.id, query_limit=most, grab_limit=slot.daily_grab_limit)
        )

    def _limited(
        self, calls: list[SearchCall], outcomes: list[IndexerOutcome], *, pressed: bool
    ) -> frozenset[int]:
        """The indexers any of *calls* was not sent to for a daily limit that a new day lifts."""
        refused = {
            slot.id: slot
            for (_, slot), outcome in zip(calls, outcomes, strict=True)
            if outcome.error == REFUSED
            and (
                pressed or slot.daily_query_limit is None or _automatic_part(slot.daily_query_limit)
            )
        }
        return frozenset(i for i, s in refused.items() if self._used_up(s, pressed=pressed))

    def _nobody_to_ask(self) -> bool:
        """Whether every indexer that searches is at the daily limit of the searches nobody
        waits for, or resting after a failure."""
        return bool(self._searching()) and not self._to_ask()

    def _searching(self) -> list[IndexerSlot]:
        return [s for s in self._indexers if s.enabled and s.search_enabled]

    def _to_ask(self, *, paced: bool = False) -> set[int]:
        """The indexers that search and are not resting nor at what searches nobody waits for
        may use of the day; with *paced*, nor ahead of its even spread."""
        searching = self._searching()
        try:
            return {
                s.id
                for s in searching
                if not self._share_gone(s, paced=paced)
                and not self._status.is_blocked(
                    s.id,
                    # What the next query is refused at: less than the day's limit.
                    query_limit=_day_allows(self._connect(), self._status, s, pressed=False)[0],
                    grab_limit=s.daily_grab_limit,
                )
            }
        except Exception:
            logger.warning("indexer status store failed", exc_info=True)
            return {s.id for s in searching}

    def _share_gone(self, slot: IndexerSlot, *, paced: bool) -> bool:
        """Whether what nobody pressed for has had its downloads or queries of the day, or with
        *paced* the queries an even spread of the backlog's part has come to by this time of the
        (UTC) day."""
        if not self._spares(slot):
            return True
        limit = slot.daily_query_limit
        if limit is None:
            return False
        conn = self._connect()
        spent = _day_allows(conn, self._status, slot, pressed=False)[1]
        if spent or not paced:
            return spent
        # The feed's part is apart: the spread is of what it leaves.
        held = feed_part(limit) if slot.rss_enabled else 0
        now = self._clock().astimezone(UTC)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        most = (_automatic_part(limit) - held) * BACKLOG_PACE * ((now - day) / timedelta(days=1))
        unasked, fed = _unasked_today(conn, slot.id, self._status.today())
        return unasked - fed >= math.ceil(most)

    def _spares(self, slot: IndexerSlot) -> bool:
        """Whether the indexer has a download to spare today for what nobody pressed for."""
        return _spares_a_download(self._connect(), slot, self._status.today())

    def _out_of_turn(self) -> frozenset[int]:
        """The indexers a search of the backlog leaves be now, as they are ahead of the day's
        spread; none where all are, as it then runs in a turn of its own."""
        try:
            if not self._to_ask(paced=True):
                return frozenset()
            return frozenset(
                s.id
                for s in self._searching()
                if self._share_gone(s, paced=True) or self._used_up(s, pressed=False)
            )
        except Exception:
            logger.warning("indexer status store failed", exc_info=True)
            return frozenset()

    def _limits_used_up(self) -> bool:
        """Whether every indexer that searches is at a daily limit."""
        searching = self._searching()
        return bool(searching) and all(self._used_up(s) for s in searching)

    def _may_ask(self, slot: IndexerSlot, *, pressed: bool) -> bool:
        """Whether the indexer may be asked one more query, counting it if so."""
        try:
            return take_query(self._connect(), self._status, slot, pressed=pressed)
        except Exception:
            # With the store unreadable, ask rather than skip every indexer.
            logger.warning("indexer status store failed", exc_info=True)
            return True

    def _settle(self, outcomes: Iterable[IndexerOutcome]) -> None:
        """One success or one failure per indexer for the whole search."""
        by_indexer: dict[int, list[IndexerOutcome]] = {}
        for o in outcomes:
            by_indexer.setdefault(o.indexer_id, []).append(o)
        for indexer_id, own in by_indexer.items():
            statuses = {o.status for o in own}
            try:
                if "ok" in statuses:
                    self._status.record_success(indexer_id)
                elif "rate_limited" in statuses:
                    waits = [o.retry_after for o in own if o.retry_after is not None]
                    self._status.record_rate_limited(indexer_id, max(waits) if waits else None)
                elif failed := [o for o in own if o.status in ("timeout", "error", "credentials")]:
                    self._status.record_failure(indexer_id, failed[0].error or failed[0].status)
            except Exception:
                logger.warning("indexer status store failed", exc_info=True)

    # --- Judging and keeping ------------------------------------------------

    def _judge(
        self,
        conn: sqlite3.Connection,
        hits: list[SearchHit],
        ctx: TitleContext,
        aired: frozenset[int],
        *,
        any_size: bool = False,
        fills: bool = False,
        every: bool = False,
        replacing: frozenset[int] = frozenset(),
    ) -> list[Verdict]:
        """A verdict on each release, once however many queries found it. One with no guid is
        left out: it could be told apart from no other, nor blocklisted. A release that is not a
        season pack is refused while an episode it holds has not aired. With *any_size* none is
        refused for want of room. With *fills* a season a person chose holds only the episodes with
        no file, as their word has it take no file's place, and one that no title goes for any
        more lacks room only beside the others; any other season pack may fill gaps
        (``_for_the_gaps``), but where one of its episodes is in *replacing*."""
        free = None if any_size else free_bytes_for(conn, ctx.unit)
        spared = wishes.spared(conn, ctx.unit.kind, ctx.unit.title_id) if fills else frozenset()
        room = allowance.room_for(conn, ctx, free, spared)
        bad = failures.bad_uploads(conn, ctx.unit.kind, ctx.unit.title_id)
        verdicts: dict[tuple[int, str], Verdict] = {}
        for hit in hits:
            if not hit.item.guid:
                logger.debug("a release from indexer %s has no guid", hit.indexer_id)
                continue
            try:
                candidate = build_candidate(hit.item, ctx, indexer_priority=hit.priority)
                if _key(candidate) not in verdicts:
                    empty = tuple(i for i in candidate.episode_ids if i not in ctx.standings)
                    judged = ctx
                    if fills and empty and candidate.season_pack and chosen(candidate, ctx):
                        judged = replace(ctx, standings={})
                    free_left = room(candidate)
                    verdict = self._verdict(
                        conn, candidate, judged, aired, free_left, bad, every=every
                    )
                    if judged is not ctx:
                        # Only now, as its size is that of the whole season.
                        filling = replace(candidate, episode_ids=empty)
                        verdict = replace(verdict, candidate=filling)
                    elif (
                        fills
                        and candidate.season_pack
                        and replacing.isdisjoint(candidate.episode_ids)
                    ):
                        verdict = self._for_the_gaps(conn, verdict, ctx, aired, free_left, bad)
                    if _key(candidate) in spared:
                        verdict = _beside_the_others(verdict)
                    verdicts[_key(candidate)] = verdict
            except sqlite3.Error:
                # The database failing is no fault of this post's.
                raise
            except Exception as exc:
                logger.warning(
                    "a release from indexer %s could not be judged: %s",
                    hit.indexer_id,
                    type(exc).__name__,
                )
        return list(verdicts.values())

    def _for_the_gaps(
        self,
        conn: sqlite3.Connection,
        verdict: Verdict,
        ctx: TitleContext,
        aired: frozenset[int],
        free: int | None,
        bad: failures.BadUploads,
    ) -> Verdict:
        """*verdict* on a season pack, or, where only episodes it need not bring refuse it, one on
        the pack for those that are missing alone, which leaves every file where it is."""
        pack = verdict.candidate
        series = pack.parsed.series
        if series is None or series.is_multi_season:
            return verdict
        if all(r.kind is RejectionKind.ROOM for r in verdict.rejections):
            return verdict
        if _on_its_way(conn, ctx.unit, pack) is not None:
            free = None  # nothing more would be fetched
        out = ctx.standings.keys() | ctx.active | search_state.stopped_items(conn, ctx.unit)
        gaps = tuple(
            i
            for i in pack.episode_ids
            if i in ctx.wanted and i not in out and not failures.lacked_by_packs(conn, i)
        )
        others = frozenset(pack.episode_ids) - set(gaps)
        if not gaps or not others:
            return verdict
        as_if = replace(
            ctx,
            standings={},
            wanted=ctx.wanted | others,
            active=ctx.active - others,
        )
        part = replace(pack, episode_ids=gaps)
        if spares := spares_titles(part, ctx):
            free = allowance.room_for(conn, ctx, free, {_key(pack)})(pack)
        found = self._verdict(conn, pack, as_if, aired, free, bad)
        if any(r.kind is not RejectionKind.ROOM for r in found.rejections):
            return verdict
        found = replace(found, candidate=part)
        return _beside_the_others(found) if spares else found

    def _verdict(
        self,
        conn: sqlite3.Connection,
        candidate: Candidate,
        ctx: TitleContext,
        aired: frozenset[int],
        free: int | None,
        bad: failures.BadUploads,
        *,
        every: bool = False,
    ) -> Verdict:
        blocklisted = failures.is_blocked(conn, ctx, candidate, bad)
        verdict = evaluate(candidate, ctx, blocklisted=blocklisted, free_bytes=free, every=every)
        if blocklisted:
            why = failures.why_blocked(conn, ctx, candidate, bad)
            theirs = replace(ctx, chosen=ctx.chosen | {_key(candidate)})
            reason = Reason.BLOCKLISTED
            if not failures.is_blocked(conn, theirs, candidate, bad):
                # Both are guesses, which a person's choice overrules.
                posted_again = bad._replace(others={}, shut={}, packs={})
                if failures.is_blocked(conn, ctx, candidate, posted_again):
                    reason = Reason.REPOST
                else:
                    reason = Reason.LIKE_A_WRONG_ONE
                    why = "it is named like a wrong copy that came, or is older than the wrong ones"
            said = tuple(
                replace(r, text=why, reason=reason) if r.reason is Reason.BLOCKLISTED else r
                for r in verdict.rejections
            )
            verdict = replace(verdict, rejections=said)
        told = any(r.reason is Reason.NOT_AIRED for r in verdict.rejections)
        if not told and holds_unaired(ctx.unit, candidate, aired):
            verdict = replace(verdict, rejections=(*verdict.rejections, _NOT_AIRED))
        return verdict

    def _record(
        self,
        conn: sqlite3.Connection,
        job_id: int,
        ctx: TitleContext,
        verdicts: list[Verdict],
        ranked: list[Candidate],
        ways: Mapping[tuple[int, str], Collection[str]],
        now: datetime,
        kept: timedelta,
    ) -> None:
        """Keep every release the search saw for *kept*, with its place among those it would
        take, and of one in doubt the *ways* it was found, for when a person chooses it."""
        places = {_key(x): i for i, c in enumerate(ranked) for x in (c, *c.fallbacks)}
        doubted = {_key(x) for c in ranked if unsure(c, ctx) for x in (c, *c.fallbacks)}
        state.purge_expired_candidates(conn, now.isoformat())
        state.record_candidates(
            conn,
            job_id,
            [
                {
                    "guid": v.candidate.guid,
                    "indexer_id": v.candidate.indexer_id,
                    "release_title": v.candidate.name,
                    "size_bytes": v.candidate.size_bytes or None,
                    "published_at": v.candidate.published_at,
                    "parsed": _parsed(v.candidate)
                    | {
                        "unsure": _key(v.candidate) in doubted,
                        "doubt": doubt_of(v.candidate, ctx),
                    }
                    | (
                        {"ways": sorted(ways.get(_key(v.candidate), ()))}
                        if _key(v.candidate) in doubted
                        else {}
                    ),
                    "rank": places.get(_key(v.candidate)),
                    "rejection": json.dumps(
                        [
                            {"kind": r.kind.value, "reason": r.reason.value, "text": r.text}
                            for r in v.rejections
                        ]
                    )
                    if v.rejections
                    else None,
                }
                for v in verdicts
            ],
            (now + kept).isoformat(),
        )


def _on_its_way(conn: sqlite3.Connection, unit: Unit, pack: Candidate) -> int | None:
    """The title's download of the release of *pack*, by whichever indexer, that has yet to be
    looked through."""
    rows = conn.execute(
        "SELECT id, release_title FROM engine_grabs WHERE kind = ? AND title_id = ?"
        " AND state IN ('sending', 'queued', 'downloading')",
        (unit.kind, unit.title_id),
    )
    return next((int(r[0]) for r in rows if name_key(r[1]) == name_key(pack.name)), None)


def _beside_the_others(verdict: Verdict) -> Verdict:
    """*verdict* on a release no title goes for: what it lacks is room beside the others."""
    said = tuple(
        replace(r, reason=Reason.NO_SPARE_ROOM) if r.reason is Reason.NO_SPACE else r
        for r in verdict.rejections
    )
    return replace(verdict, rejections=said)


def _claim(conn: sqlite3.Connection, job_id: int, now: str) -> sqlite3.Row | None:
    """Start the search *job_id* if it still waits, and return its row; None if it does not."""
    with state.own_transaction(conn):
        started = conn.execute(
            "UPDATE engine_search_jobs SET started_at = ? WHERE id = ?"
            " AND started_at IS NULL AND finished_at IS NULL",
            (now, job_id),
        ).rowcount
        if started != 1:
            return None
        row: sqlite3.Row | None = conn.execute(
            "SELECT * FROM engine_search_jobs WHERE id = ?", (job_id,)
        ).fetchone()
    return row


def _automatic_part(limit: int) -> int:
    # One at least: a small limit must not leave mediaman fetching nothing by itself.
    return max(min(1, limit), int(limit * AUTOMATIC_SHARE))


def feed_part(limit: int) -> int:
    """The queries of a daily *limit* the feed may read with: one at least, where the automatic
    share holds any."""
    return max(1, int(limit * RSS_SHARE)) if _automatic_part(limit) else 0


def _unasked_key(indexer_id: int) -> str:
    return f"unasked_queries:{indexer_id}"


def _unasked_today(conn: sqlite3.Connection, indexer_id: int, day: date) -> tuple[int, int]:
    """The queries of *day* nobody pressed for, and those of them that read the feed."""
    row = conn.execute(
        "SELECT value FROM engine_meta WHERE key = ?", (_unasked_key(indexer_id),)
    ).fetchone()
    try:
        of, asked, fed = json.loads(row[0]) if row else (None, 0, 0)
        return (int(asked), int(fed)) if of == day.isoformat() else (0, 0)
    except (ValueError, TypeError):
        return 0, 0


def fed_today(conn: sqlite3.Connection, slot: IndexerSlot, status: IndexerStatusService) -> int:
    """The queries the feed has read with today."""
    return _unasked_today(conn, slot.id, status.today())[1]


def _day_allows(
    conn: sqlite3.Connection,
    status: IndexerStatusService,
    slot: IndexerSlot,
    *,
    pressed: bool,
    feed: bool = False,
) -> tuple[int | None, bool]:
    """What the day's whole count of queries may come to with one more, and whether the share of
    what nobody pressed for is gone."""
    limit = slot.daily_query_limit
    if limit is None:
        return None, False
    unasked, fed = _unasked_today(conn, slot.id, status.today())
    automatic = _automatic_part(limit)
    if feed:
        return limit, unasked >= automatic or fed >= feed_part(limit)
    # What the feed has yet to read with is nobody else's; never more than the share still
    # holds, so a press has its half. From a press never the only query of the day.
    most = min(feed_part(limit) - fed, automatic - unasked, limit - automatic if pressed else limit)
    kept = max(0, most) if slot.rss_enabled else 0
    return limit - kept, not pressed and unasked + kept >= automatic


def take_query(
    conn: sqlite3.Connection,
    status: IndexerStatusService,
    slot: IndexerSlot,
    *,
    pressed: bool,
    feed: bool = False,
) -> bool:
    """Count one more query against the indexer's day, unless it may not be asked."""
    with _COUNTING:
        most, spent = _day_allows(conn, status, slot, pressed=pressed, feed=feed)
        if spent or not status.begin_query(
            slot.id, query_limit=most, grab_limit=slot.daily_grab_limit
        ):
            return False
        if slot.daily_query_limit is not None and not pressed:
            day = status.today()
            unasked, fed = _unasked_today(conn, slot.id, day)
            value = json.dumps([day.isoformat(), unasked + 1, fed + feed])
            with state.own_transaction(conn):
                conn.execute(
                    "INSERT INTO engine_meta (key, value) VALUES (?, ?)"
                    " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (_unasked_key(slot.id), value),
                )
        return True


def within_share(
    conn: sqlite3.Connection,
    candidate: Candidate,
    ctx: TitleContext,
    indexers: Mapping[int, IndexerSlot],
    day: date,
) -> Candidate | None:
    """*candidate*, to be fetched though nobody asked, with only the copies whose indexer has a
    download to spare for that, or None when none has. One a person chose is theirs."""
    if chosen(candidate, ctx):
        return candidate
    copies = [
        c
        for c in (candidate, *candidate.fallbacks)
        if _spares_a_download(conn, indexers.get(c.indexer_id), day)
    ]
    return replace(copies[0], fallbacks=tuple(copies[1:])) if copies else None


def _spares_a_download(conn: sqlite3.Connection, slot: IndexerSlot | None, day: date) -> bool:
    if slot is None or not slot.enabled:
        return False
    if slot.daily_grab_limit is None:
        return True
    # Not the shared count, which holds what people pressed for too.
    (taken,) = conn.execute(
        "SELECT COUNT(*) FROM engine_grabs WHERE indexer_id = ? AND asked = 0"
        " AND origin != 'press' AND attempt > 0 AND created_at >= ?",
        (slot.id, day.isoformat()),
    ).fetchone()
    return bool(taken < _automatic_part(slot.daily_grab_limit))


def _key(c: Candidate) -> tuple[int, str]:
    return c.indexer_id, c.guid


def _hit_key(hit: SearchHit) -> tuple[int, str]:
    return hit.indexer_id, hit.item.guid


def _kept_for_chosen(verdicts: Iterable[Verdict], ctx: TitleContext) -> frozenset[int]:
    """What waits for room for a release a person chose: none that is in doubt comes before it."""
    return frozenset(
        slot
        for v in verdicts
        if chosen(v.candidate, ctx)
        and v.rejections
        and all(r.reason is Reason.NO_SPACE for r in v.rejections)
        for slot in _slots(v.candidate, ctx)
    )


def _choices_for(conn: sqlite3.Connection, job: sqlite3.Row) -> list[dict[str, Any]]:
    """The choices of a release that a search of the job's unit tells of: one made in a search of a
    whole show is of any season."""
    return [
        one
        for one in state.chosen_releases(conn, job["kind"], job["title_id"])
        if one["season"] in (None, job["season_number"])
    ]


def _with_new_posts(
    conn: sqlite3.Connection, job: sqlite3.Row, found: _Found, ctx: TitleContext
) -> TitleContext:
    """*ctx* with what *found* has of the releases chosen by other posts than were known, which are
    kept: the person's word was on the upload, whoever lists it."""
    new: set[tuple[int, str]] = set()
    for one in _choices_for(conn, job):
        known = set(one["copies"])
        uploads = [
            (name_key(post["release_title"]), (one["wish"]["size"], post["published_at"]))
            for post in one.get("wish", {}).get("posts", ())
        ]
        for hit in found.hits:
            item, post = hit.item, _hit_key(hit)
            if post in known or not item.guid:
                continue
            name, upload = name_key(item.title), (item.size or 0, iso_utc(item.pubdate))
            if any(name == its and are_one_upload(upload, other) for its, other in uploads):
                known.add(post)
                new.add(post)
                kept = {
                    "indexer_id": post[0],
                    "guid": post[1],
                    "release_title": item.title,
                    "published_at": upload[1],
                }
                ref = one["wish"]["ref"]
                state.add_post(conn, job["kind"], job["title_id"], ref, kept, hit.way)
    return replace(ctx, chosen=ctx.chosen | new) if new else ctx


def _ways_to(one: Mapping[str, Any], ctx: TitleContext) -> list[Sequence[str]]:
    """The queries that bring each post of the choice *one*: those that did, or of a post kept
    without them every one that can have."""
    any_way = [
        r.way for r in every_query(ctx, [e for e in ctx.episodes if e.id in one["episodes"]])
    ]
    return [ways or any_way for ways in one.get("ways") or [()] * len(one["copies"])]


def _choices_unheard(conn: sqlite3.Connection, job: sqlite3.Row, now: datetime) -> None:
    """A search that told nothing of the releases chosen for the job's unit counts for none of the
    time they are not seen."""
    for one in _choices_for(conn, job):
        nothing = [state.Look()] * len(one["copies"])
        state.look_for_chosen(conn, job["kind"], job["title_id"], one["copies"], now, nothing)


def _end_choices(
    conn: sqlite3.Connection, job: sqlite3.Row, found: _Found, ctx: TitleContext, now: datetime
) -> str:
    """End each choice of a release a person made for the job's unit that this search showed to be
    gone or to be taken no more; how the search ended then, or "".

    That a post is not there is told only once its indexer answered every query that brings it, in
    this search or in several. It is gone where that is so a second time (``look_for_chosen``): an
    answer may be empty by a passing fault."""
    there = {row[0] for row in conn.execute("SELECT id FROM engine_indexers")}
    brought: dict[tuple[int, str], set[str]] = {}
    for hit in found.hits:
        brought.setdefault(_hit_key(hit), set()).add(hit.way)
    said = {
        (r["indexer_id"], r["guid"]): {one["reason"] for one in json.loads(r["rejection"] or "[]")}
        for r in conn.execute(
            "SELECT indexer_id, guid, rejection FROM engine_release_candidates"
            " WHERE search_job_id = ?",
            (job["id"],),
        )
    }
    ended = ""
    for one in _choices_for(conn, job):
        posts, read = one["copies"], found.read | found.followed
        looks = [
            state.Look(
                seen=frozenset(brought.get(post, ())),
                missed={w: (post[0], w) in found.read for w in ways if (post[0], w) in read},
                needs=frozenset(ways),
                heard=post[0] in found.heard,
            )
            for post, ways in zip(posts, _ways_to(one, ctx), strict=True)
        ]
        gone = state.look_for_chosen(conn, job["kind"], job["title_id"], posts, now, looks)
        left = [
            post
            for post, is_gone in zip(posts, gone, strict=True)
            if post[0] in there and not is_gone and not found_gone(conn, job["kind"], post[1])
        ]
        # With nothing said against it, it was not taken all the same: the grab was refused.
        if all(post in said and (not said[post] or said[post] - _PASSES) for post in left):
            state.forget_chosen(conn, job["kind"], job["title_id"], posts)
            ended = ended or search_state.CHOSEN_OVER if left else search_state.CHOSEN_GONE
    return ended


def _of_its_season(hits: list[SearchHit], ctx: TitleContext) -> list[SearchHit]:
    """*hits* but those whose names give seasons that can hold no episode of the season searched
    for: judging a long show's every release again takes seconds."""
    season = ctx.unit.season
    # Anime names are read through the whole show, so their season says little.
    if season is None or ctx.series_type == "anime":
        return hits
    theirs = {season, *(scene_season(e) for e in ctx.episodes if e.season == season)}

    def may(hit: SearchHit) -> bool:
        series = parse_release(hit.item.title, "tv", ctx.series_type).series
        return series is None or not series.seasons or not theirs.isdisjoint(series.seasons)

    return [h for h in hits if may(h)]


def _for_what_is_missing(verdicts: list[Verdict], ctx: TitleContext) -> list[Verdict]:
    """*verdicts*, but one that may be another show's, and that only files there keep out, is taken
    for the episodes without one: nothing surer may ever bring those."""

    def kept_out(v: Verdict) -> bool:
        return any(r.kind is RejectionKind.EXISTING_FILE for r in v.rejections)

    found = []
    for v in verdicts:
        missing = tuple(e for e in v.candidate.episode_ids if e not in ctx.standings)
        if kept_out(v) and missing and _takeable(v, replace_existing=True):
            rest = replace(v.candidate, episode_ids=missing)
            alone = evaluate(rest, ctx, blocklisted=False, free_bytes=None)
            if a_surer_may_come(rest, ctx) and not kept_out(alone):
                v = Verdict(rest)
        found.append(v)
    return found


def _still_tried(
    verdicts: list[Verdict], ctx: TitleContext, stopped: frozenset[int], enough: frozenset[int]
) -> list[Verdict]:
    """Those of *verdicts* whose release holds nothing of *stopped* and takes the place of no file
    of *enough*, which are tried no more, nor may be another title's where a person chose which waits
    for room."""
    kept_for = _kept_for_chosen(verdicts, ctx)
    return [
        v
        for v in verdicts
        if stopped.isdisjoint(_slots(v.candidate, ctx))
        and not _replaces(v.candidate, ctx, enough)
        and (kept_for.isdisjoint(_slots(v.candidate, ctx)) or not unsure(v.candidate, ctx))
    ]


def _none_taken(
    conn: sqlite3.Connection, ctx: TitleContext, verdicts: list[Verdict], tried: Iterable[Verdict]
) -> str:
    """How a search that took none of *verdicts* ended: ``NO_SPACE`` when only want of room kept
    one out of those still *tried*, ``UNSURE_NO_SPACE`` when it may be another title's, as any such,
    ``ALL_LEFT_OUT`` when only its group did, ``UNNAMED_PACKS`` when there was nothing else."""
    full = [
        v.candidate
        for v in tried
        if v.rejections and all(r.reason is Reason.NO_SPACE for r in v.rejections)
    ]
    if full:
        spared = all(unsure(c, ctx) for c in full)
        return search_state.UNSURE_NO_SPACE if spared else search_state.NO_SPACE
    if any(
        v.rejections and {r.reason for r in v.rejections} == {Reason.NO_SPARE_ROOM} for v in tried
    ):
        return search_state.NO_SPACE
    if any(v.rejections and {r.reason for r in v.rejections} == {Reason.DEAD_GROUP} for v in tried):
        return search_state.ALL_LEFT_OUT
    only = _only_unnamed_packs(conn, ctx, verdicts)
    return search_state.UNNAMED_PACKS if only else "none_taken"


def _only_unnamed_packs(
    conn: sqlite3.Connection, ctx: TitleContext, verdicts: list[Verdict]
) -> bool:
    """Whether all that *verdicts* have of what the show misses are packs left out as their
    videos' names say no episode. One downloaded for the show, and held for them, is told of by
    itself, and so is what keeps further packs out while enough are held."""
    if ctx.unit.kind == "movie":
        return False
    missing = ctx.wanted - ctx.evicted - ctx.active - ctx.standings.keys()
    found = [
        v.candidate
        for v in verdicts
        if not missing.isdisjoint(v.candidate.episode_ids)
        and not any(r.reason in _NOT_THIS_TITLE for r in v.rejections)
    ]
    held = {
        row[0]
        for row in conn.execute(
            "SELECT release_title FROM engine_grabs"
            " WHERE kind = 'tv' AND title_id = ? AND state = 'held'",
            (ctx.unit.title_id,),
        )
    }
    untold = False
    for candidate in found:
        if failures.blocked_for_its_names(conn, ctx, candidate):
            untold |= candidate.name not in held
        elif not failures.too_many_untold(conn, candidate):
            return False
    return untold


def _short_of_room(
    conn: sqlite3.Connection,
    verdicts: Iterable[Verdict],
    ctx: TitleContext,
    aired: frozenset[int],
    now: datetime,
) -> list[Candidate]:
    """What the search would take of what is out and missing, were there room: what takes the place
    of a file, be it another show's, only where nothing else brings it, and what may be another
    title's, which no room is made for, only where nothing else does either."""
    found = [
        v.candidate
        for v in verdicts
        if v.rejections
        and all(r.reason is Reason.NO_SPACE for r in v.rejections)
        and any(
            s not in ctx.standings
            and s not in ctx.mistaken
            and (ctx.unit.kind == "movie" or s in aired)
            for s in _slots(v.candidate, ctx)
        )
    ]
    others = allowance.with_another_shows_file(conn, {i for c in found for i in c.episode_ids})
    there = ctx.standings.keys() | others
    fills = [c for c in found if there.isdisjoint(_slots(c, ctx))]
    ranked = rank(fills or found, ctx, now=now)
    return best_set(sorted(ranked, key=lambda c: unsure(c, ctx)), ctx)


def _takeable(verdict: Verdict, *, replace_existing: bool) -> bool:
    """Whether a grab takes the verdict's release: with no rejection, or with
    *replace_existing* and rejections only about the files there."""
    return all(
        replace_existing and r.kind is RejectionKind.EXISTING_FILE for r in verdict.rejections
    )


def _goes_ahead(c: Candidate, ctx: TitleContext, soon: Collection[int]) -> bool:
    """Whether *c* waits for no other of its title: it holds some of *soon*, which a person
    asked for, or they picked it."""
    return chosen(c, ctx) or any(slot in soon for slot in _slots(c, ctx))


def _slots(c: Candidate, ctx: TitleContext) -> tuple[int, ...]:
    return c.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)


def _filling(verdict: Verdict, missing: set[int]) -> Verdict:
    """A pack that brings an episode there is no file of is not refused for the files of others."""
    if not verdict.candidate.season_pack or missing.isdisjoint(verdict.candidate.episode_ids):
        return verdict
    said = tuple(r for r in verdict.rejections if r.reason is not Reason.NOT_AN_UPGRADE)
    return replace(verdict, rejections=said)


def _replaces(c: Candidate, ctx: TitleContext, slots: frozenset[int]) -> bool:
    """Whether the release holds any of *slots* and takes the place of a file."""
    held = _slots(c, ctx)
    return not slots.isdisjoint(held) and any(s in ctx.standings for s in held)


def _file_sources(conn: sqlite3.Connection, unit: Unit) -> set[tuple[int, str]]:
    """The (indexer id, guid) of each release the unit's files there were imported from."""
    if unit.kind == "movie":
        sql = (
            "SELECT g.indexer_id, g.guid FROM engine_movies m"
            " JOIN engine_movie_files f ON f.id = m.file_id"
            " JOIN engine_grabs g ON g.id = f.imported_from_grab_id WHERE m.id = ?"
        )
        params: tuple[int, ...] = (unit.title_id,)
    else:
        sql = (
            "SELECT DISTINCT g.indexer_id, g.guid FROM engine_episodes e"
            " JOIN engine_episode_files f ON f.id = e.file_id"
            " JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
            " WHERE e.series_id = ? AND e.season_number = ?"
        )
        params = (unit.title_id, unit.season or 0)
    return {(r[0], r[1]) for r in conn.execute(sql, params) if r[1] is not None}


def _stopped_since(conn: sqlite3.Connection, unit: Unit, since: str) -> frozenset[int]:
    """The title's episodes (or the movie) a person stopped a download of after *since*."""
    rows = conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id WHERE g.kind = ? AND g.title_id = ?"
        " AND g.state = 'cancelled' AND g.last_error = ? AND g.state_since >= ?",
        (unit.kind, unit.title_id, STOPPED, since),
    )
    return frozenset(row[0] for row in rows)


def _parsed(c: Candidate) -> dict[str, object]:
    """What the parse gave, for a later look; never the item's link, which holds the key."""
    return {
        "quality": c.quality.name,
        "revision": {"version": c.revision.version, "real": c.revision.real},
        "release_group": c.parsed.release_group,
        "languages": list(c.languages),
        "dolby_vision": c.dolby_vision,
        "season_pack": c.season_pack,
        "episode_ids": list(c.episode_ids),
    }
