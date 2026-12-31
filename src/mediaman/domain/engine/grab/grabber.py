"""Take a release: refuse it, or record the grab, fetch its NZB and hand it to the client.

Nothing goes out before the grab and its items are written, so two grabs can never cover
the same episode or movie, and a crash never loses one that was sent. A grab says it
replaces a file through its origin ``upgrade``; one that does so unasked must first be
allowed by ``allowance``.

When the download client gives no answer, or fails in a way it does not document, the grab
is looked for in the client's queue and history before it is sent again: such an add may
still have landed. A grab the client could not take waits in state ``sending`` and is sent
again every ``RESEND_INTERVAL_S`` by the resend thread, which ``start`` starts, to the client
saved by then; one ``grab`` call keeps to the client it began with. At most
``WAITING_CAP`` grabs wait, and a grab past that is refused with ``WaitingFull`` before
anything is written or fetched. One still waiting after ``WAITING_LIMIT`` is failed as ours,
unless the client is known to have it, or nothing is sent for its news server's fault. A grab
cancelled while it is sent or waits is not sent again, and a send of it that landed is taken
back out of the client.

That limit counts only while the client answers and the disk the grab goes to is there: until
then a grab keeps its NZB for up to ``KEPT_FOR``, so its release is not fetched again and again.
Nothing is sent to a disk that is away, and nothing is taken for a library with no other.

The waiting grabs live in memory only: after a restart, a grab still in ``sending`` must be
looked for by its tracking id in the client, and failed as ours when the client lacks it.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Protocol

from mediaman.domain.engine import failures, placing, state
from mediaman.domain.engine.api import (
    HOME_RULES,
    Asks,
    ChoiceWaits,
    EngineError,
    EngineUnavailable,
    Evicted,
    GrabRefused,
    NamesNoEpisode,
    Reason,
    RejectionKind,
    ReleaseGone,
    TooManyGone,
)
from mediaman.domain.engine.clients.base import (
    DownloadClient,
    DownloadClientError,
    DownloadJob,
    DownloadNoAnswerError,
    DownloadRefusedError,
)
from mediaman.domain.engine.config_store import download_kind
from mediaman.domain.engine.decide.specs import in_doubt, unsure
from mediaman.domain.engine.decide.types import Candidate, TitleContext, Unit, Verdict
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.nzb_fetch import (
    HostPacer,
    blocked_everywhere,
    fetch_first,
    none_may_serve,
)
from mediaman.domain.engine.grab.nzb_names import names_no_episode
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import asking, places, presence
from mediaman.domain.engine.search import space
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)


#: The download client's priority for a grab a person pressed for.
PRESS_PRIORITY = 100
#: For what follows of what a person asked for: the next release after theirs failed, another copy,
#: the rest of a press. Ahead of all but a press, which alone has its number: it starts a new try.
FOLLOW_UP_PRIORITY = 99
#: For a new episode the RSS feed brought.
NEW_EPISODE_PRIORITY = 50
#: For a retry nobody waits for: ahead of the backlog, behind what is new.
RETRY_PRIORITY = 0
#: For upgrades and the backlog.
LOW_PRIORITY = -50

RESEND_INTERVAL_S = 30.0
#: The most grabs that wait for the client at once; one more is refused instead.
WAITING_CAP = 100
#: No other grab is taken either once the NZBs that wait are this large together.
WAITING_BYTES = 64 * 1024**2
#: A grab the client has not taken in this long is failed.
WAITING_LIMIT = timedelta(hours=1)
#: How long a grab waits for a client that does not answer, or for its library's disk. What was
#: posted may be taken down in time, so an older NZB is not worth sending.
KEPT_FOR = timedelta(days=7)
#: How long a release its indexer no longer has is blocklisted, as it may be posted back, and one
#: NZBGet turned away as one it had before, which it forgets in time.
GONE_FOR = timedelta(days=7)
#: The blocklist's reason for one.
GONE = "the release is gone"
#: Gone releases of so many different titles from one indexer, within GONE_WITHIN and with none
#: fetched between, say that its download path is broken. One title's releases can all be dead.
GONE_IN_A_ROW = 3
#: A broken path fails every grab as it comes, so it shows within one round of searches;
#: releases taken down are found hours or days apart.
GONE_WITHIN = timedelta(hours=1)
#: An indexer that said so many of one title's releases are gone within GONE_WITHIN is asked for
#: no more of them for now: a broken one is not asked for a whole list.
GONE_PER_TITLE = 5
#: How long such an indexer is then left alone.
BROKEN_HOLD = timedelta(hours=1)
#: The blocklist's reason for what such an indexer said is gone: off again once it serves an
#: NZB, else after GONE_FOR like the rest.
SUSPECT = "the release is gone, as the indexer's others are"


#: Why nothing is downloaded while NZBGet is still to be told of a new disk.
SETTING_UP = "mediaman is setting up a disk. This goes on once it is done."


class WaitingFull(EngineUnavailable):
    """Too many grabs wait for the download client, or its news server gives nothing: no other
    release can be taken now, so a caller walking a list of picks stops instead of trying the
    next."""


class LibraryAway(WaitingFull):
    """The disk of the title's library is away: nothing is taken for it until it is back."""


class LibraryWaking(LibraryAway):
    """That disk has not answered yet, and may only be waking."""


class LibraryShut(LibraryAway):
    """mediaman could not write to that folder when it was chosen."""

    def __init__(self, message: str, asks: Asks) -> None:
        super().__init__(message)
        self.asks = asks


class HeldBack(GrabRefused):
    """The allowance does not let this upgrade, or right copy of another show's file, be sent now;
    *for_room* where only room is wanting."""

    def __init__(self, message: str, *, for_room: bool = False) -> None:
        super().__init__(message)
        self.for_room = for_room


class LacksRoom(GrabRefused):
    """Only want of room keeps the release out."""


class SendTo(Protocol):
    """Where grabs go: the download client, its row and its category for each kind of library."""

    @property
    def client(self) -> DownloadClient: ...
    @property
    def client_id(self) -> int | None: ...
    @property
    def categories(self) -> Mapping[str, str]: ...


@dataclass(frozen=True)
class _Waiting:
    """A grab whose NZB is fetched and not yet in the client."""

    grab_id: int
    tracking_id: str
    name: str
    category: str
    priority: int
    since: datetime
    nzb: bytes = field(repr=False)


class Grabber:
    def __init__(
        self,
        indexers: Mapping[int, IndexerSlot],
        status: IndexerStatusService,
        *,
        connect: Callable[[], sqlite3.Connection] = get_db,
        pacer: HostPacer | None = None,
        clock: Callable[[], datetime] = now_utc,
        resend_interval: float = RESEND_INTERVAL_S,
        on_sent: Callable[[], None] | None = None,
        send_to: Callable[[], SendTo],
        look_in: Callable[[], DownloadClient | None],
    ) -> None:
        """Each grab and resend asks *send_to* where to go, so a changed client is followed; it
        raises ``EngineUnavailable`` while nothing may be sent. *look_in* gives the client saved
        now even then, to look for what was sent and take it back. *on_sent* is called after the
        client took a grab (to wake the watcher); its failure is logged and goes no further."""
        self._send_to = send_to
        self._look_in = look_in
        self._on_sent = on_sent
        self._indexers = indexers
        self._status = status
        # Called on the thread that uses it: get_db gives each thread its own connection.
        self._connect = connect
        self._pacer = pacer or HostPacer()
        self._clock = clock
        self._resend_interval = resend_interval
        self._waiting: dict[int, _Waiting] = {}
        #: Waiting grabs the client is known to hold, which only their state write is owed.
        self._in_client: set[int] = set()
        #: When each waiting grab last could not be tried, its client or library's disk away.
        self._untried: dict[int, datetime] = {}
        #: The client gave no answer when last asked what it holds.
        self._silent = False
        #: By indexer, the title of each guid it lately said is gone, and when, since it last
        #: served an NZB.
        self._gone_in_a_row: dict[int, dict[str, tuple[tuple[str, int], datetime]]] = {}
        self._lock = threading.Lock()
        #: Held from the look at the room, or at whether an upgrade may be sent, until the grab
        #: is written.
        self._record_lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the resend thread, unless it already runs; it can be started again after
        ``stop``. Raises ``RuntimeError`` while a thread told to stop has not ended yet, so
        two never run at once."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                if self._stopping.is_set():
                    raise RuntimeError("the resend thread has not stopped yet")
                return
            # A loop told to stop keeps its own event, so it cannot be woken by this start.
            self._stopping = threading.Event()
            self._thread = threading.Thread(
                target=self._resend_loop,
                args=(self._stopping,),
                name="engine-grab-resend",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        with self._lock:
            self._stopping.set()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def grab(
        self,
        verdict: Verdict,
        ctx: TitleContext,
        *,
        origin: str,
        replace_existing: bool = False,
        requested_by: int | None = None,
        asked: bool = False,
        only_way: bool = False,
        pressed: bool = False,
        picked: bool = False,
        spared: bool = False,
        by_hand: bool = False,
        ref: str | None = None,
        still_wanted: Callable[[sqlite3.Connection], bool] | None = None,
    ) -> str:
        """Take the verdict's release for the title of *ctx* and return the grab's ref, *ref* where
        it has one already.

        *origin* is why it is taken: ``press``, ``rss``, ``backlog``, ``retry``, or
        ``upgrade`` (which needs *replace_existing*). With *replace_existing* it is stored
        as ``upgrade``, and a release whose rejections are all ``EXISTING_FILE`` is taken.
        *asked* says a person asked for it, which ``press`` says by itself; unasked, one that
        replaces files, be they another show's, is refused (``HeldBack``) while the allowance
        holds it back. *only_way* says nothing else brought what is missing of it. One *pressed*
        for is asked for however many of the title's are gone, and though its indexer is backing
        off. *picked* says the same, and that a person chose this very release; any other takes the
        place of a file only where it is surely the title's, whoever asked. *by_hand*, with
        *picked*, says they chose it from every copy on offer: ``HOME_RULES`` do not refuse it.
        *spared* says that
        no title goes for it all the same: it takes only room that none would go for.
        *still_wanted* is asked last, under the write lock the grab is stored with: where it says
        no, as when a file was recorded since the release was judged, nothing is sent.
        A grab the client could not take yet is returned too: it waits for the client.
        A pack whose NZB lists videos nobody could tell apart is not sent (``NamesNoEpisode``).
        Raises ``Evicted``, ``GrabRefused`` (as ``LacksRoom`` where only room is wanting),
        ``ReleaseGone`` and ``EngineUnavailable``, the
        last as ``WaitingFull`` when too many grabs already wait for the client, or as
        ``LibraryAway``.
        """
        if origin == "upgrade" and not replace_existing:
            raise ValueError("an upgrade grab replaces a file: pass replace_existing")
        target = self._send_to()
        candidate = verdict.candidate
        unit = ctx.unit
        slots = candidate.episode_ids if unit.kind == "tv" else (unit.title_id,)
        conn = self._connect()
        if ctx.evicted.intersection(slots) or _evicted(conn, unit, slots):
            raise Evicted(f"{candidate.name}: part of what it holds was evicted")
        refused = [
            r
            for r in verdict.rejections
            if not (replace_existing and r.kind is RejectionKind.EXISTING_FILE)
            and not (picked and r.kind is RejectionKind.GROUP)
            and not (by_hand and r.reason in HOME_RULES)
        ]
        if any(r.kind is not RejectionKind.ROOM for r in refused):
            if found_gone(conn, unit.kind, candidate.guid):
                raise ReleaseGone(f"{candidate.name}: {GONE}")
            if untold := _held_untold(conn, unit, candidate):
                raise NamesNoEpisode(untold)
            said = "; ".join(r.text for r in (refused if by_hand else verdict.rejections))
            if any(r.reason is Reason.CHOICE_WAITS for r in refused):
                raise ChoiceWaits(said)
            raise GrabRefused(said)
        if not picked and in_doubt(candidate, ctx):
            raise GrabRefused(f"{candidate.name}: it may be another title's than the file there")
        if origin != "press" and failures.deleted_by_hand(
            conn, unit.kind, unit.title_id, candidate.name
        ):
            raise GrabRefused(f"{candidate.name}: deleted by hand in the download client")

        pressed = pressed or picked
        if not pressed and blocked_everywhere(candidate, self._indexers, self._status):
            raise EngineUnavailable(
                f"{candidate.name}: every indexer that offers it is backing off or over its"
                " daily grab limit"
            )
        offered = [c.indexer_id for c in (candidate, *candidate.fallbacks)]
        if not pressed and self._asked_enough(unit, offered):
            raise TooManyGone(
                f"{candidate.name}: too many releases of the title are gone from its indexers;"
                " tried again later"
            )

        with self._lock:
            full = len(self._waiting) >= WAITING_CAP
            full = full or sum(len(w.nzb) for w in self._waiting.values()) >= WAITING_BYTES
        if full:
            raise WaitingFull(f"{candidate.name}: too many grabs wait for the download client")
        if places.nzbget_waits(conn, self._clock()):
            raise WaitingFull(SETTING_UP)
        if placing.shared_roots(conn, unit) is None:
            folder = presence.library_away(conn, unit.kind, unit.title_id)
        else:
            folder = placing.away_folder(conn, unit)
            file = "movie" if unit.kind == "movie" else "episode"
            if not presence.files_away(conn).isdisjoint((file, slot) for slot in slots):
                raise GrabRefused(f"{candidate.name}: a file it would replace can’t be read now")
        if folder:
            if presence.waking(folder):
                raise LibraryWaking(presence.WAKING.format(folder=folder))
            if asks := asking.pages(conn).get(folder):
                raise LibraryShut(presence.why_away(conn, folder), asks)
            raise LibraryAway(presence.why_away(conn, folder))

        waited_for = origin == "press" or asked
        asked = asked or picked or origin == "press"
        priority = _priority(origin, replace_existing=replace_existing, asked=asked)
        # The right copy of what is there as another show's file is no more urgent than a better
        # one, unless a person picked it: that they started its search is no word on it.
        upgrades = replace_existing and any(s in ctx.standings for s in slots)
        others = allowance.with_another_shows_file(conn, candidate.episode_ids)
        if unit.kind == "movie":
            # Another film's file is none of this one's, whoever said so.
            others |= ctx.mistaken
        fills = any(s not in ctx.standings and s not in others for s in slots)
        still_there = bool(others) if unit.kind == "movie" else allowance.is_spared(conn, slots)
        still_there = still_there and not picked
        limited = still_there or (not asked and (upgrades or bool(others)))
        doubted = spared or (not picked and unsure(candidate, ctx))
        if refused:
            # No title goes for one in doubt, so it does not wait for that.
            short = GrabRefused if doubted else LacksRoom
            raise short(f"{candidate.name}: {refused[0].text}")
        tracking_id = ref or uuid.uuid4().hex
        shared = placing.shared_roots(conn, unit) is not None

        def look_again() -> None:
            if still_wanted is not None and not still_wanted(conn):
                raise GrabRefused(f"{candidate.name}: what it holds is no longer wanted")

        quality, revision = candidate.quality, candidate.revision
        try:
            # One at a time, from reading the room to the grab that reserves it. A library on
            # one disk reads none here, and a person's grab never waits on a disk that hangs.
            one_at_a_time = shared or limited or doubted
            with self._record_lock if one_at_a_time else contextlib.nullcontext():
                if limited:
                    size = candidate.size_bytes
                    alone = only_way and fills and not still_there
                    if upgrades and not asked:
                        why = allowance.held_back(
                            conn, unit, slots, size, self._clock(), only_way=alone
                        )
                    else:
                        why = None if alone else allowance.short_of_room(conn, unit, size)
                    if why:
                        raise HeldBack(
                            f"{candidate.name}: {why}", for_room=why == allowance.NO_SPARE_ROOM
                        )
                spare = allowance.spare_room(conn, unit) if doubted else None
                if spare is not None and candidate.size_bytes > spare:
                    raise HeldBack(f"{candidate.name}: no title goes for it, and it does not fit")
                root = _place(
                    conn,
                    unit,
                    slots,
                    candidate,
                    asked=asked,
                    doubted=doubted,
                    # Placed by the same room it was let through by.
                    spare_only=doubted
                    or (limited and not (only_way and fills and not still_there)),
                )
                grab_id = state.begin_grab(
                    conn,
                    tracking_id=tracking_id,
                    kind=unit.kind,
                    title_id=unit.title_id,
                    release_title=candidate.name,
                    origin="upgrade" if replace_existing else origin,
                    now=self._now(),
                    episode_ids=candidate.episode_ids if unit.kind == "tv" else (),
                    movie_id=unit.title_id if unit.kind == "movie" else None,
                    guid=candidate.guid,
                    indexer_id=candidate.indexer_id,
                    size_bytes=candidate.size_bytes or None,
                    quality_source=quality.source.name.lower(),
                    quality_resolution=quality.resolution,
                    quality_modifier=quality.modifier.name.lower(),
                    quality_name=quality.name,
                    revision_version=revision.version,
                    revision_real=revision.real,
                    priority=priority,
                    requested_by=requested_by,
                    asked=int(asked),
                    picked=int(picked),
                    unsure=int(doubted),
                    client_id=target.client_id,
                    root_folder_id=None if root is None else root.id,
                    first=look_again,
                )
        except state.Held as exc:
            raise GrabRefused(f"{candidate.name}: {exc}") from exc
        except state.GrabRefused as exc:
            raise GrabRefused(f"{candidate.name}: a download already covers it") from exc
        if not (limited or doubted):
            allowance.make_way(conn, self._clock())

        gone: list[Candidate] = []
        try:
            fetched = fetch_first(
                candidate, self._indexers, self._status, self._pacer, on_gone=gone.append,
                pressed=pressed, waited_for=waited_for,
            )  # fmt: skip
        except Exception as exc:
            # A link may sit in an error this module did not raise, so only ours are kept.
            error = str(exc) if isinstance(exc, EngineError) else type(exc).__name__
            gone_everywhere = isinstance(exc, ReleaseGone)
            self._fail(
                conn, grab_id, error, our_fault=not gone_everywhere, counted=False, served=False
            )
            raise
        finally:
            for copy in gone:
                self._remember_gone(conn, unit, copy)

        served = fetched.candidate
        self._serves(conn, served.indexer_id)
        if served is not candidate:
            try:
                state.set_grab_source(
                    conn,
                    grab_id,
                    guid=served.guid,
                    indexer_id=served.indexer_id,
                    release_title=served.name,
                    now=self._now(),
                )
            except Exception as exc:
                self._fail(conn, grab_id, type(exc).__name__, our_fault=True)
                raise
        row = state.get_grab(conn, grab_id)
        if row is not None and row["state"] == "cancelled":
            return tracking_id  # cancelled while its NZB was fetched: nothing goes out
        if _is_pack(candidate) and names_no_episode(fetched.nzb):
            self._leave_out(conn, grab_id, unit, candidate, failures.UNNAMED)
            raise NamesNoEpisode(failures.UNNAMED)
        kind = download_kind(conn, _kind(ctx))
        waiting = _Waiting(
            grab_id,
            tracking_id,
            served.name,
            target.categories[kind]
            if root is None
            else places.category_for(root, kind, target.categories),
            priority,
            self._clock(),
            fetched.nzb,
        )
        if not self._hand_over(conn, waiting, target.client):
            raise GrabRefused(f"{candidate.name}: the download client refused it")
        return tracking_id

    def resend_waiting(self) -> None:
        """Hand each waiting grab to the client, unless the client already has it or the
        grab has moved on; one that still cannot go waits for the next round. Releases found
        gone ``GONE_FOR`` ago come off the blocklist too."""
        self._forget_gone()
        with self._lock:
            waiting = list(self._waiting.values())
        if not waiting:
            return
        conn = self._connect()
        self._silent = False
        for w in waiting:
            try:
                self._resend(conn, w)
            except Exception:
                logger.exception("sending %s again failed", w.name)

    def _resend(self, conn: sqlite3.Connection, w: _Waiting) -> None:
        row = state.get_grab(conn, w.grab_id)
        if row is not None and row["state"] == "cancelled":
            if self._clock() - w.since >= WAITING_LIMIT:
                logger.warning(
                    "%s was cancelled and the client never said whether it has it", w.name
                )
                self._forget(w)
            else:
                self._withdraw(w)
            return
        if row is None or row["state"] != "sending":
            self._forget(w)
            return
        now = self._clock()
        if now - w.since >= WAITING_LIMIT and self._kept_back():
            self._untried[w.grab_id] = now
            return  # nor is the client read for it at each round, however long that lasts
        root = places.root_of_grab(conn, w.grab_id)
        away = places.nzbget_waits(conn, now) or (
            root is not None and presence.root_away(conn, root)
        )
        if not (away or self._silent):  # one client that gives no answer is asked once a round
            self._hand_over(conn, w)
        with self._lock:
            expirable = w.grab_id in self._waiting and w.grab_id not in self._in_client
        if (away or self._silent) and now - w.since < KEPT_FOR:
            self._untried[w.grab_id] = now
        elif expirable and now - self._untried.get(w.grab_id, w.since) >= WAITING_LIMIT:
            self._forget(w)
            self._fail(
                conn, w.grab_id, "the download client did not take it in time", our_fault=True
            )

    def _hand_over(
        self, conn: sqlite3.Connection, w: _Waiting, client: DownloadClient | None = None
    ) -> bool:
        """Give the NZB to *client*, or, for a resend (None), to the client saved now once it
        is seen not to have it already; False when the client refused it (the grab is failed
        then). One the client could not take waits; raises ``WaitingFull`` when too many already
        wait (the grab is failed then)."""
        try:
            job_id = self._send(w, client)
        except DownloadRefusedError:
            try:
                why = "the download client refused it"
                self._fail(conn, w.grab_id, why, our_fault=False, counted=False)
            except Exception:
                logger.exception("%s was refused and its grab not failed; it waits", w.name)
                self._hold(w, in_client=False)
                return False
            self._forget(w)
            return False
        except WaitingFull as exc:
            logger.debug("%s waits: %s", w.name, exc)
            self._wait(conn, w)
            return True
        except Exception as exc:
            logger.warning("%s waits for the download client: %s", w.name, type(exc).__name__)
            self._wait(conn, w)
            return True
        try:
            state.set_grab_state(conn, w.grab_id, "queued", self._now(), client_job_id=job_id)
        except (ValueError, LookupError):
            # The watcher found it in the client first and moved it on, or it is gone, or it
            # was cancelled while the add was on its way.
            row = state.get_grab(conn, w.grab_id)
            if row is not None and row["state"] == "cancelled":
                self._withdraw(w, client)
                return True
        except Exception:
            # The client has it: the resend finds it there and writes the state.
            logger.exception("%s is in the download client and its grab not moved on", w.name)
            self._hold(w, in_client=True)
            self._notify_sent()
            return True
        self._forget(w)
        self._notify_sent()
        return True

    def _send(self, w: _Waiting, client: DownloadClient | None) -> str:
        """The client's job id for the grab: from a new add to *client*, or, for a resend
        (None), found in the client saved now or added to it."""
        if client is None:
            job = self._find(w.tracking_id, self._saved_client())
            if job is not None:
                return job.client_id
            client = self._send_to().client
        unanswered: Exception
        try:
            return client.add_nzb(w.nzb, w.name, w.category, w.priority, w.tracking_id)
        except DownloadClientError as exc:
            if not isinstance(exc, DownloadNoAnswerError):
                raise  # refused, or known to have sent nothing
            unanswered = exc
        except Exception as exc:
            unanswered = exc  # an error the client does not document: the add may have landed
        job = self._find(w.tracking_id, client)
        if job is None:
            raise unanswered
        return job.client_id

    def _saved_client(self) -> DownloadClient:
        client = self._look_in()
        if client is None:
            raise EngineUnavailable("no download client is set up")
        return client

    def _kept_back(self) -> bool:
        """Whether nothing may be sent just now for a reason that passes by itself: then the
        client is not why a grab waits, and it goes on waiting."""
        try:
            self._send_to()
        except WaitingFull:
            return True
        except EngineUnavailable:
            return False
        return False

    def _withdraw(self, w: _Waiting, client: DownloadClient | None = None) -> None:
        """Take a cancelled grab's job out of the client, where a send may have put it, and
        forget the grab; while the client cannot tell, it waits for the next round."""
        try:
            client = client or self._saved_client()
            job = self._find(w.tracking_id, client)
            if job is not None:
                client.remove(job)
        except Exception as exc:
            logger.warning("%s was cancelled and waits to leave the client: %s", w.name, exc)
            self._hold(replace(w, nzb=b""), in_client=True)  # never sent again
            return
        self._forget(w)

    def _wait(self, conn: sqlite3.Connection, w: _Waiting) -> None:
        with self._lock:
            full = w.grab_id not in self._waiting and len(self._waiting) >= WAITING_CAP
            if not full:
                self._waiting[w.grab_id] = w
        if full:
            self._fail(
                conn, w.grab_id, "too many grabs wait for the download client", our_fault=True
            )
            raise WaitingFull(f"{w.name}: too many grabs wait for the download client") from None

    def _hold(self, w: _Waiting, *, in_client: bool) -> None:
        """Keep *w* for the resend whatever the cap: its grab must not be failed here. With
        *in_client*, the client has it, so the resend must not fail it for waiting too long."""
        with self._lock:
            self._waiting[w.grab_id] = w
            if in_client:
                self._in_client.add(w.grab_id)

    def _notify_sent(self) -> None:
        if self._on_sent is None:
            return
        try:
            self._on_sent()
        except Exception:
            logger.exception("the hook after a grab was sent failed")

    def _find(self, tracking_id: str, client: DownloadClient) -> DownloadJob | None:
        """The client's job for the grab, in its queue or history; raises
        ``DownloadClientError`` when the client cannot tell."""
        self._silent = True
        jobs = (*client.queue(), *client.history())
        self._silent = False
        for job in jobs:
            if job.tracking_id == tracking_id:
                return job
        return None

    def _forget(self, w: _Waiting) -> None:
        with self._lock:
            self._waiting.pop(w.grab_id, None)
            self._in_client.discard(w.grab_id)
            self._untried.pop(w.grab_id, None)

    def _fail(
        self,
        conn: sqlite3.Connection,
        grab_id: int,
        error: str,
        *,
        our_fault: bool,
        counted: bool = True,
        served: bool = True,
    ) -> None:
        """Fail a grab the client never took. Unless *counted*, the title's searches do not
        count from it; unless *served*, the indexer handed nothing over."""
        # Only while sending: the watcher may already follow the grab in the client.
        failed = state.fail_sending_grab(
            conn, grab_id, self._now(), error=error, our_fault=our_fault
        )
        if failed and not counted:
            # Holding no item, it is no grab of the title: the count of searches and the wait
            # between them go on, so what cannot be had is not asked for every few minutes.
            with state.own_transaction(conn):
                conn.execute("DELETE FROM engine_grab_items WHERE grab_id = ?", (grab_id,))
        if not served:
            # No attempt: the indexer's share of downloads leaves it out.
            with state.own_transaction(conn):
                conn.execute("UPDATE engine_grabs SET attempt = 0 WHERE id = ?", (grab_id,))

    def _leave_out(
        self, conn: sqlite3.Connection, grab_id: int, unit: Unit, candidate: Candidate, why: str
    ) -> None:
        """Fail a grab before it is sent and take its release for the title no more, with nothing
        counted against either."""
        self._fail(conn, grab_id, why, our_fault=True, counted=False)
        for copy in (candidate, *candidate.fallbacks):
            state.add_blocklist(
                conn,
                unit.kind,
                unit.title_id,
                copy.name,
                self._now(),
                guid=copy.guid,
                indexer_id=copy.indexer_id,
                published_at=copy.published_at,
                size_bytes=copy.size_bytes or None,
                reason=why,
            )

    def _remember_gone(self, conn: sqlite3.Connection, unit: Unit, copy: Candidate) -> None:
        with self._lock:
            streak = self._lately_gone(copy.indexer_id)
            streak[copy.guid] = ((unit.kind, unit.title_id), self._clock())
            broken = len({title for title, _ in streak.values()}) >= GONE_IN_A_ROW
            guids = tuple(streak)
        try:
            state.add_blocklist(
                conn,
                unit.kind,
                unit.title_id,
                copy.name,
                self._now(),
                guid=copy.guid,
                indexer_id=copy.indexer_id,
                published_at=copy.published_at,
                size_bytes=copy.size_bytes or None,
                reason=SUSPECT if broken else GONE,
            )
            if broken:
                self._rest_broken(conn, copy.indexer_id, guids)
        except Exception:
            # Not remembered, it is only asked for once more.
            logger.exception("blocklisting %s, which is gone, failed", copy.name)

    def _lately_gone(self, indexer_id: int) -> dict[str, tuple[tuple[str, int], datetime]]:
        """What the indexer said is gone within ``GONE_WITHIN``; call with the lock held."""
        since = self._clock() - GONE_WITHIN
        streak = self._gone_in_a_row.get(indexer_id, {})
        lately = {guid: seen for guid, seen in streak.items() if seen[1] > since}
        self._gone_in_a_row[indexer_id] = lately
        return lately

    def may_fetch(self, unit: Unit, offered: Collection[int]) -> bool:
        """Whether any of the indexers *offered*, which have a release of the title, would be asked
        for it now."""
        blocked = none_may_serve(offered, self._indexers, self._status)
        return not blocked and not self._asked_enough(unit, offered)

    def _asked_enough(self, unit: Unit, offered: Collection[int]) -> bool:
        """Whether every indexer *offered*, those with the release, has lately said ``GONE_PER_TITLE`` of
        the title's releases are gone."""
        title = (unit.kind, unit.title_id)
        with self._lock:
            return all(
                [t for t, _ in self._lately_gone(indexer_id).values()].count(title)
                >= GONE_PER_TITLE
                for indexer_id in offered
            )

    def _rest_broken(
        self, conn: sqlite3.Connection, indexer_id: int, guids: tuple[str, ...]
    ) -> None:
        """Leave the indexer alone for a while and hold what led to it as its own fault."""
        why = "its download links all answer that the release is gone"
        logger.warning("indexer %s is left alone: %s", indexer_id, why)
        self._status.record_failure(indexer_id, why, minimum_backoff=BROKEN_HOLD)
        marks = ", ".join("?" * len(guids))
        with state.own_transaction(conn):
            conn.execute(
                "UPDATE engine_blocklist SET reason = ? WHERE reason = ? AND indexer_id = ?"  # nosec B608
                f" AND guid IN ({marks})",
                (SUSPECT, GONE, indexer_id, *guids),
            )

    def _serves(self, conn: sqlite3.Connection, indexer_id: int) -> None:
        """The indexer served an NZB: what it said was gone while it seemed broken comes off the
        blocklist."""
        with self._lock:
            self._gone_in_a_row.pop(indexer_id, None)
        try:
            with state.own_transaction(conn):
                conn.execute(
                    "DELETE FROM engine_blocklist WHERE reason = ? AND indexer_id = ?",
                    (SUSPECT, indexer_id),
                )
        except Exception:
            # They come off by their age instead.
            logger.exception("clearing what indexer %s said was gone failed", indexer_id)

    def _forget_gone(self) -> None:
        conn = self._connect()
        with state.own_transaction(conn):
            conn.execute(
                "DELETE FROM engine_blocklist WHERE reason IN (?, ?, ?) AND created_at < ?",
                (GONE, SUSPECT, failures.SKIPPED, (self._clock() - GONE_FOR).isoformat()),
            )

    def _now(self) -> str:
        return self._clock().isoformat()

    def _resend_loop(self, stopping: threading.Event) -> None:
        while not stopping.wait(self._resend_interval):
            try:
                self.resend_waiting()
            except Exception:
                logger.exception("sending waiting grabs again failed")


def _place(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: Collection[int],
    candidate: Candidate,
    *,
    asked: bool,
    doubted: bool,
    spare_only: bool,
) -> places.Root | None:
    """The folder the download goes to, None where the title has none. For a library on several
    disks it raises where there is no room; on one, room was judged with the release."""
    if placing.shared_roots(conn, unit) is None:
        return placing.home(conn, unit)
    rooms = allowance.spare_rooms(conn) if spare_only else space.Rooms(conn)
    chosen = placing.choose(conn, unit, slots, candidate.size_bytes, asked=asked, rooms=rooms)
    if chosen is None or chosen.evicts:
        short = GrabRefused if doubted else LacksRoom
        raise short(f"{candidate.name}: there is no room for it")
    return chosen.root


def _priority(origin: str, *, replace_existing: bool, asked: bool) -> int:
    if asked:
        return PRESS_PRIORITY if origin == "press" else FOLLOW_UP_PRIORITY
    if replace_existing:
        return LOW_PRIORITY  # a retry of it too: it waits as any other upgrade does
    if origin == "retry":
        return RETRY_PRIORITY
    if origin == "rss" and not replace_existing:
        return NEW_EPISODE_PRIORITY
    return LOW_PRIORITY


def _kind(ctx: TitleContext) -> str:
    """The kind of library the title is, as download clients name their categories."""
    if ctx.unit.kind == "movie":
        return "movie"
    return "anime" if ctx.series_type == "anime" else "tv"


def found_gone(conn: sqlite3.Connection, kind: str, guid: str) -> bool:
    """Whether the blocklist holds the release because its indexer no longer had it."""
    row = conn.execute(
        "SELECT 1 FROM engine_blocklist WHERE kind = ? AND guid = ? AND reason IN (?, ?)",
        (kind, guid, GONE, SUSPECT),
    ).fetchone()
    return row is not None


def _is_pack(candidate: Candidate) -> bool:
    return candidate.season_pack or len(candidate.episode_ids) > 1


def _held_untold(conn: sqlite3.Connection, unit: Unit, candidate: Candidate) -> str | None:
    """Why the release is blocklisted, where that is that nobody could tell its videos apart."""
    rows = conn.execute(
        "SELECT reason FROM engine_blocklist WHERE kind = ? AND guid = ? AND reason IS NOT NULL",
        (unit.kind, candidate.guid),
    ).fetchall()
    return next((str(r["reason"]) for r in rows if failures.cannot_tell(r["reason"])), None)


def _evicted(conn: sqlite3.Connection, unit: Unit, slots: tuple[int, ...]) -> bool:
    """Whether the store has any of *slots* evicted now, whatever the context was told."""
    if unit.kind == "movie":
        row = conn.execute(
            "SELECT 1 FROM engine_movies WHERE id = ? AND evicted_at IS NOT NULL", (unit.title_id,)
        ).fetchone()
        return row is not None
    if not slots:
        return False
    marks = ", ".join("?" * len(slots))
    row = conn.execute(
        "SELECT 1 FROM engine_episodes e JOIN engine_seasons n"
        " ON n.series_id = e.series_id AND n.season_number = e.season_number"
        f" WHERE e.id IN ({marks}) AND n.evicted_at IS NOT NULL LIMIT 1",
        slots,
    ).fetchone()
    return row is not None
