"""The fast path: a search runs as soon as it is asked for, on the runner's own threads.

A press writes its search job and returns; a job thread claims it, asks every indexer every
query at once and waits for them all, each indexer for at most ``PER_INDEXER_S`` and the whole
search for at most ``DEADLINE_S``; whatever has not answered by then is dropped. It then judges
what came back, ranks what it would take, keeps every release it saw for ``CANDIDATES_KEPT``
and grabs the set that covers the most wanted episodes. The threads are built by ``start``.

A press is meant to reach the download client within about 30 s: ``DEADLINE_S`` searching, then
no new grab starts once ``GRAB_BUDGET_S`` has gone on grabbing, and each fetch has its own
budget (``FETCH_BUDGET_S``). What a press leaves ungrabbed is queued as a retry search. A query
counts against an indexer's daily budget only once it is sent; one that never started by the
deadline is logged and not counted.

An indexer's health is settled once per search from all its answers, so one slow indexer is
counted as failing once, not once per query. Searches nobody pressed for leave
``1 - AUTOMATIC_SHARE`` of each indexer's daily queries for the ones a person asks for. A
search that finds nothing is no failure. In shadow mode nothing is grabbed.

What each search found is also kept in memory for ``CANDIDATES_KEPT``, download links and
all (the stored candidates leave the links out, as they carry the indexer's key), so a failed
download's next release is grabbed by ``retry_next`` without asking the indexers again. After a
restart nothing is kept, and a retry search is queued instead.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from mediaman.domain.engine import shadow, state
from mediaman.domain.engine.api import (
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    GrabRefused,
    Rejection,
    RejectionKind,
    Release,
    ReleaseGone,
    TitleKey,
    UnknownTitle,
)
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.rank import best_set, rank
from mediaman.domain.engine.decide.specs import evaluate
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
from mediaman.domain.engine.grab.grabber import Grabber, WaitingFull
from mediaman.domain.engine.indexers.search import (
    IndexerOutcome,
    IndexerSlot,
    SearchHit,
    SearchRequest,
    SearchResult,
    search_all,
)
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.search.context import (
    NoProfile,
    aired_ids,
    holds_unaired,
    load_context,
    unit_for,
)
from mediaman.domain.engine.search.queries import (
    episode_queries,
    movie_query,
    searched_episodes,
    season_queries,
)
from mediaman.domain.engine.search.space import free_bytes_for, has_room
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

PER_INDEXER_S = 8.0
DEADLINE_S = 10.0
CANDIDATES_KEPT = timedelta(hours=6)
#: The share of an indexer's daily query limit searches nobody pressed for may use.
AUTOMATIC_SHARE = 0.8
#: A press starts no new grab once it has been grabbing this long; see ``FETCH_BUDGET_S``.
GRAB_BUDGET_S = 4.0
#: Searches run side by side, up to this many; the queries come most useful first, and those
#: past ``MAX_QUERIES`` are left out and logged.
JOB_WORKERS = 2
MAX_QUERIES = 32
#: Queries in flight at once, across all searches; each fans out to the indexers on the
#: shared indexer pool. Queries not yet sent at the deadline are dropped.
QUERY_WORKERS = 8
#: The most titles whose search results are kept in memory for ``retry_next``.
KEPT_TITLES = 256
#: Rejections that say a release is not for this title, season or episode at all.
_NOT_THIS_TITLE = frozenset(
    {Reason.UNPARSED, Reason.WRONG_TITLE, Reason.NO_EPISODE, Reason.WRONG_SEASON}
)
_NOT_AIRED = Refusal(
    RejectionKind.PROFILE, "an episode it holds has not aired yet", Reason.NOT_AIRED
)
#: The grab origin of a search's reason; one replacing a file is stored as an upgrade.
_ORIGINS = {"press": "press", "retry": "retry"}


@dataclass(frozen=True)
class _Found:
    hits: list[SearchHit]
    #: Whether any indexer answered any query.
    answered: bool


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
        # One pool for searches and their queries; it makes threads only as work arrives.
        # Searches wait on queries, so at most JOB_WORKERS of them hold a thread at a time.
        self._pool: ThreadPoolExecutor | None = None
        self._pending: deque[int] = deque()
        self._running = 0
        self._pending_lock = threading.Lock()
        #: What recent searches found, by title, oldest title first, for ``retry_next``.
        self._kept: OrderedDict[tuple[str, int], list[tuple[datetime, list[SearchHit]]]] = (
            OrderedDict()
        )
        self._kept_lock = threading.Lock()

    def start(self) -> None:
        """Build the pool, which starts no thread until work comes; does nothing while it is
        already built."""
        if self._pool is not None:
            return
        self._pool = ThreadPoolExecutor(
            JOB_WORKERS + QUERY_WORKERS, thread_name_prefix="engine-search"
        )

    def stop(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        with self._pending_lock:
            self._pending.clear()

    # --- Searches that grab -----------------------------------------------

    def press(self, unit: Unit, *, requested_by: int | None = None) -> int:
        """Queue a search a person asked for, start that search at once and return its job id;
        a search left waiting from before does not go ahead of it."""
        job_id = search_state.enqueue(
            self._connect(), unit, "press", self._clock().isoformat(), requested_by=requested_by
        )
        if self._pool is not None:
            with self._pending_lock:
                self._pending.append(job_id)
            self._dispatch()
        return job_id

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
        waits. A search for what is no longer wanted is closed unrun."""
        conn = self._connect()
        now = self._clock()
        job = search_state.claim_next(conn, now.isoformat())
        return None if job is None else self._execute(conn, job, now)

    def run_job(self, job_id: int) -> str | None:
        """Run the search *job_id* and return how it ended; None when it no longer waits,
        because another thread took it or it was closed."""
        conn = self._connect()
        now = self._clock()
        job = _claim(conn, job_id, now.isoformat())
        return None if job is None else self._execute(conn, job, now)

    def _execute(self, conn: sqlite3.Connection, job: sqlite3.Row, now: datetime) -> str:
        outcome = "error"
        try:
            outcome = self._run(conn, job, now)
        except Exception:
            logger.exception("search %s failed", job["id"])
        finally:
            state.finish_search_job(conn, job["id"], outcome, self._clock().isoformat())
        return outcome

    def _run(self, conn: sqlite3.Connection, job: sqlite3.Row, now: datetime) -> str:
        unit = Unit(job["kind"], job["title_id"], job["season_number"])
        try:
            ctx = load_context(conn, unit, now)
        except UnknownTitle:
            return "unknown_title"
        except NoProfile:
            return "no_profile"
        aired = aired_ids(conn, unit, now)
        if unit.kind == "movie":
            if unit.title_id not in ctx.wanted:
                # A job run by its id skips claim_next's check that it is still wanted.
                return search_state.EVICTED if ctx.evicted else search_state.NOT_WANTED
            requests = [movie_query(ctx)]
        else:
            episodes = searched_episodes(ctx, aired)
            if not episodes:
                return "nothing_wanted"
            requests = episode_queries(ctx, episodes)
        found = self._search(requests, pressed=job["reason"] == "press")
        if not found.answered:
            return "unavailable"
        self._keep(unit, found.hits, now)
        verdicts = self._judge(conn, found.hits, ctx, aired)
        ranked = rank((v.candidate for v in verdicts if v.accepted), ctx, now=now)
        self._record(conn, job["id"], verdicts, ranked, now)
        if not verdicts:
            return "none_found"
        if not ranked:
            return "none_taken"
        if engine_mode() != "on":
            picks = best_set(ranked, ctx)
            logger.info("shadow: would grab %s", ", ".join(c.name for c in picks))
            shadow.record(conn, picks, ranked, ctx, origin="search", now=now)
            return "shadow"
        return self._grab(ranked, ctx, job["reason"], job["requested_by"])

    def _grab(
        self, ranked: list[Candidate], ctx: TitleContext, reason: str, requested_by: int | None
    ) -> str:
        """Grab the best set; a pick that is gone, refused or cannot be fetched now gives way to
        the next best for what it held. A press stops starting grabs after ``GRAB_BUDGET_S``."""
        origin = _ORIGINS.get(reason, "backlog")
        ends = self._clock() + timedelta(seconds=GRAB_BUDGET_S) if reason == "press" else None
        grabbed = 0
        unavailable = False
        free = free_bytes_for(self._connect(), ctx.unit)
        covered: set[int] = set()
        left = list(ranked)
        while True:
            picks = best_set([c for c in left if not covered & set(_slots(c, ctx))], ctx)
            if not picks:
                break
            left = [c for c in left if not any(c is p for p in picks)]
            for pick in picks:
                if ends is not None and self._clock() >= ends:
                    logger.info("the press ran out of time before %s; queued a retry", pick.name)
                    search_state.enqueue(
                        self._connect(), ctx.unit, "retry", self._clock().isoformat()
                    )
                    return "grabbed" if grabbed else "out_of_time"
                if not has_room(free, pick.size_bytes):
                    logger.info("%s was not taken: the picks before it leave no room", pick.name)
                    continue
                slots = _slots(pick, ctx)
                try:
                    self._grabber.grab(
                        Verdict(pick),
                        ctx,
                        origin=origin,
                        replace_existing=any(s in ctx.standings for s in slots),
                        requested_by=requested_by,
                    )
                except (GrabRefused, ReleaseGone) as exc:
                    logger.info("%s was not taken: %s", pick.name, exc)
                    continue
                except Evicted:
                    return "grabbed" if grabbed else "grab_evicted"
                except WaitingFull as exc:
                    logger.warning("grabbing %s: %s", pick.name, exc)
                    return "grabbed" if grabbed else "unavailable"
                except EngineUnavailable as exc:
                    logger.warning("grabbing %s: %s", pick.name, exc)
                    unavailable = True
                    continue
                grabbed += 1
                covered.update(slots)
                if free is not None:
                    free -= pick.size_bytes
        if grabbed:
            return "grabbed"
        return "unavailable" if unavailable else "grab_failed"

    def retry_next(self, unit: Unit) -> str:
        """Grab the next release for *unit*, whose download failed, from what searches found in
        the last ``CANDIDATES_KEPT``, each judged again now (the failed one is blocklisted by
        then); when none is taken, queue a retry search. Returns how it ended."""
        conn = self._connect()
        now = self._clock()
        hits = self._kept_hits(unit, now)
        outcome = "none_kept"
        if hits:
            outcome = self._retry(conn, unit, hits, now)
            if outcome in ("grabbed", "shadow"):
                return outcome
        search_state.enqueue(conn, unit, "retry", now.isoformat())
        return outcome

    def _retry(
        self, conn: sqlite3.Connection, unit: Unit, hits: list[SearchHit], now: datetime
    ) -> str:
        try:
            ctx = load_context(conn, unit, now)
        except UnknownTitle:
            return "unknown_title"
        except NoProfile:
            return "no_profile"
        verdicts = self._judge(conn, hits, ctx, aired_ids(conn, unit, now))
        stopped = _given_up_slots(conn, ctx)
        ranked = rank(
            (
                v.candidate
                for v in verdicts
                if v.accepted and not stopped & set(_slots(v.candidate, ctx))
            ),
            ctx,
            now=now,
        )
        if not ranked:
            return "none_taken"
        if engine_mode() != "on":
            picks = best_set(ranked, ctx)
            logger.info("shadow: would grab %s", ", ".join(c.name for c in picks))
            shadow.record(conn, picks, ranked, ctx, origin="retry", now=now)
            return "shadow"
        return self._grab(ranked, ctx, "retry", None)

    def _keep(self, unit: Unit, hits: list[SearchHit], now: datetime) -> None:
        key = (unit.kind, unit.title_id)
        with self._kept_lock:
            fresh = [k for k in self._kept.pop(key, []) if now - k[0] < CANDIDATES_KEPT]
            self._kept[key] = [*fresh, (now, hits)]
            while len(self._kept) > KEPT_TITLES:
                self._kept.popitem(last=False)

    def _kept_hits(self, unit: Unit, now: datetime) -> list[SearchHit]:
        with self._kept_lock:
            kept = self._kept.get((unit.kind, unit.title_id), [])
            return [h for when, hits in kept if now - when < CANDIDATES_KEPT for h in hits]

    # --- Searches that only look --------------------------------------------

    def search_releases(
        self, key: TitleKey, season: int | None = None, episode: int | None = None
    ) -> tuple[Release, ...]:
        """What the indexers offer for the title, or one season or episode of it: what the
        engine would take first, best first, then the rest with their rejections. Eviction,
        wanting and downloads under way are left to ``grab``, as the contract has it."""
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
        if not requests:
            return ()
        verdicts = [
            v
            for v in self._judge(conn, self._answered(requests).hits, ctx, aired)
            if not any(r.reason in _NOT_THIS_TITLE for r in v.rejections)
            and (episode is None or episodes[0].id in v.candidate.episode_ids)
        ]
        by_key = {_key(v.candidate): v for v in verdicts}
        listed = [
            *rank((v.candidate for v in verdicts if v.accepted), ctx, now=now),
            *rank((v.candidate for v in verdicts if not v.accepted), ctx, now=now),
        ]
        numbers = {e.id: e for e in ctx.episodes}
        return tuple(
            self._release(key, c, by_key[_key(c)].rejections, numbers, now) for c in listed
        )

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
        return any(
            all(r.kind is RejectionKind.EXISTING_FILE for r in v.rejections)
            for v in self._judge(conn, self._answered(requests).hits, ctx, aired)
        )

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
            replace(ctx, wanted=frozenset(slots), evicted=frozenset(), active=frozenset()),
        )

    def _answered(self, requests: list[SearchRequest]) -> _Found:
        found = self._search(requests, pressed=True)
        if not found.answered:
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
            rejections=tuple(Rejection(r.kind, r.text) for r in rejections),
        )

    # --- Asking the indexers ------------------------------------------------

    def _search(self, requests: list[SearchRequest], *, pressed: bool) -> _Found:
        """Every query on every indexer that may be asked, all at once; what answered by the
        deadline."""
        pool = self._pool
        if pool is None:
            raise EngineUnavailable("the search runner is not started")
        if len(requests) > MAX_QUERIES:
            logger.warning("%d queries left out of a search", len(requests) - MAX_QUERIES)
            requests = requests[:MAX_QUERIES]
        ends = time.monotonic() + self._deadline_s
        futures = [pool.submit(self._ask, r, ends, pressed=pressed) for r in requests]
        done, late = wait(futures, timeout=self._deadline_s)
        unasked = sum(future.cancel() for future in late)
        results: list[SearchResult] = []
        for future in done:
            try:
                result = future.result()
            except Exception:
                logger.exception("an indexer search failed")
                continue
            if result is None:
                unasked += 1
            else:
                results.append(result)
        if unasked:
            logger.warning("%d of %d queries were not sent by the deadline", unasked, len(requests))
        outcomes = [o for r in results for o in r.outcomes]
        self._settle(outcomes)
        return _Found(
            hits=[h for r in results for h in r.hits],
            answered=any(o.status == "ok" for o in outcomes),
        )

    def _ask(self, request: SearchRequest, ends: float, *, pressed: bool) -> SearchResult | None:
        """One query on every indexer that may be asked, counted as it is sent, in what is left
        of the search's time; None when none is left."""
        left = ends - time.monotonic()
        if left <= 0:
            return None
        slots = [s for s in self._indexers if self._may_ask(s, pressed=pressed)]
        if not slots:
            return SearchResult()
        return search_all(
            slots, request, deadline_s=left, per_indexer_s=min(self._per_indexer_s, left)
        )

    def _may_ask(self, slot: IndexerSlot, *, pressed: bool) -> bool:
        """Whether the indexer may be asked one more query, counting it if so."""
        if not (slot.enabled and slot.search_enabled):
            return False
        limit = slot.daily_query_limit
        if limit is not None and not pressed:
            limit = int(limit * AUTOMATIC_SHARE)
        try:
            return self._status.begin_query(
                slot.id, query_limit=limit, grab_limit=slot.daily_grab_limit
            )
        except Exception:
            # With the store unreadable, ask rather than skip every indexer.
            logger.warning("indexer status store failed", exc_info=True)
            return True

    def _settle(self, outcomes: list[IndexerOutcome]) -> None:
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
    ) -> list[Verdict]:
        """A verdict on each release, once however many queries found it. One with no guid is
        left out: it could be told apart from no other, nor blocklisted. A release that is not a
        season pack is refused while an episode it holds has not aired."""
        free = free_bytes_for(conn, ctx.unit)
        verdicts: dict[tuple[int, str], Verdict] = {}
        for hit in hits:
            if not hit.item.guid:
                logger.debug("a release from indexer %s has no guid", hit.indexer_id)
                continue
            candidate = build_candidate(hit.item, ctx, indexer_priority=hit.priority)
            if _key(candidate) in verdicts:
                continue
            blocklisted = state.is_blocklisted(
                conn,
                ctx.unit.kind,
                candidate.name,
                guid=candidate.guid,
                indexer_id=candidate.indexer_id,
                published_at=candidate.published_at,
            )
            verdict = evaluate(candidate, ctx, blocklisted=blocklisted, free_bytes=free)
            if holds_unaired(ctx.unit, candidate, aired):
                verdict = replace(verdict, rejections=(*verdict.rejections, _NOT_AIRED))
            verdicts[_key(candidate)] = verdict
        return list(verdicts.values())

    def _record(
        self,
        conn: sqlite3.Connection,
        job_id: int,
        verdicts: list[Verdict],
        ranked: list[Candidate],
        now: datetime,
    ) -> None:
        """Keep every release the search saw, with its place among those it would take."""
        places = {_key(x): i for i, c in enumerate(ranked) for x in (c, *c.fallbacks)}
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
                    "parsed": _parsed(v.candidate),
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
            (now + CANDIDATES_KEPT).isoformat(),
        )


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


def _key(c: Candidate) -> tuple[int, str]:
    return c.indexer_id, c.guid


def _slots(c: Candidate, ctx: TitleContext) -> tuple[int, ...]:
    return c.episode_ids if ctx.unit.kind == "tv" else (ctx.unit.title_id,)


def _given_up_slots(conn: sqlite3.Connection, ctx: TitleContext) -> frozenset[int]:
    """The episodes (or the movie) of seasons that gave up: nothing is grabbed in their place,
    not even as part of a pack that also holds a season still being tried."""
    unit = ctx.unit
    seasons = {
        r[0]
        for r in conn.execute(
            "SELECT season_number FROM engine_wanted_attempts WHERE kind = ? AND title_id = ?"
            " AND gave_up_at IS NOT NULL",
            (unit.kind, unit.title_id),
        )
    }
    if unit.kind == "movie":
        return frozenset({unit.title_id}) if seasons else frozenset()
    return frozenset(e.id for e in ctx.episodes if e.season in seasons)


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
