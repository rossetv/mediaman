"""Make room for a title because an admin asked for it, with eviction on or off.

They are shown exactly which titles would go, the fewest at the front of the disk's line that
make enough room, and only those can ever go: one that is no longer as it was shown stays, and
none takes its place. Showing them removes nothing and keeps nothing.

The evictor's own pass carries the order out, with its reckoning of what a disk is short of and
its guarded removal. It looks at every title again just before each goes, and lets none go once
those left could not make the room whole.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from mediaman.domain.engine import current
from mediaman.domain.engine.api import NO_ROOM, QueueItem, QueueStatus, TitleKey
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.copies import check_now
from mediaman.domain.eviction.disks import LibraryDisk, library_disks, remember_disks, stamps_now
from mediaman.domain.eviction.incoming import _by_path, notice_key
from mediaman.domain.eviction.line import Candidate, line_for
from mediaman.domain.eviction.orders import (
    LASTS,
    Order,
    Ordered,
    by_press,
    end_orders,
    forget_orders,
    hold,
    read_orders,
    save_orders,
    unfinished,
    write_orders,
)
from mediaman.domain.eviction.removed import read_there, read_watch, removals, save_watch
from mediaman.domain.eviction.removing import DiskHangs
from mediaman.domain.eviction.run import (
    _DISK_AUDIT_ID,
    _foresee,
    _go,
    _Look,
    _named,
    _notice,
    _Pass,
    _Plan,
    _Room,
    _stop,
    _take_back,
)
from mediaman.domain.library.activity.sources import PlexSession
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    fetch_deletion,
    fetch_eviction_ids,
    tracked_paths,
)
from mediaman.domain.setup import plex_server
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.evicted import not_evicted
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

# Why a title that was shown stays, as words after its name.
_REMOVED = "was removed meanwhile"
_CHANGED = "changed meanwhile"
_WATCHED = "was watched meanwhile"
_LATER_STAYS = "stays, as a later season does"
_NO_COPY = "can’t be found to download again"
_CANNOT_GO = "can’t be deleted now"
_NOT_BACK = "stays, as the space of what went before hasn’t come back"
#: The same by its status in the line, or the reason of that status.
_STAYS = {
    "kept": "was kept meanwhile",
    "playing": "is playing",
    "downloading": "has another copy on its way",
    "arrived_today": "has something new",
    "unreadable": "can’t be read",
    "dates_unread": "has dates that can’t be read",
    "hand_picked": "is a hand-picked copy",
    "not_tracked": "can’t be downloaded again",
    "not_in_arr": "can’t be downloaded again",
    "outside_folders": "is where mediaman may not delete",
    "cannot_delete": "has files mediaman can’t delete",
    "hardlinked": "has files linked elsewhere",
    "shared_file": "shares its files with another title",
    "later_season_stays": _LATER_STAYS,
    "none_found": _NO_COPY,
}


class Refused(Exception):
    """No room can be made at a press. *code* is one of: not_enough, room_now, busy, disk_stopped,
    disk_unknown, not_sure, plex_unread. *need* and *frees* are told of not_enough."""

    def __init__(self, code: str, message: str, *, need: int = 0, frees: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.need = need
        self.frees = frees


@dataclass(frozen=True)
class Share:
    """What goes from one disk, the first in line first, and the bytes it is short of."""

    disk: LibraryDisk
    need: int
    #: What must be free there for the downloads to be written.
    room: int
    titles: tuple[tuple[Candidate, Ordered], ...]
    #: The titles of the better copies nobody asked for that are stopped first.
    stops: tuple[str, ...] = ()


@dataclass(frozen=True)
class Shown:
    """What a person is shown before they press."""

    key: str
    title: str
    refs: tuple[str, ...]
    shares: tuple[Share, ...]
    #: Every disk as it was read for this.
    disks: tuple[LibraryDisk, ...]

    @property
    def digest(self) -> str:
        """The same only while the same titles would go for it, each as it was."""
        return _digest(
            [
                self.key,
                [[s.disk.disk_key, [_told(one) for _, one in s.titles]] for s in self.shares],
                self.stops,
            ]
        )

    @property
    def stops(self) -> list[str]:
        """The titles of the better copies that are stopped for it."""
        return sorted({title for share in self.shares for title in share.stops})

    @property
    def need(self) -> int:
        return sum(share.need for share in self.shares)

    @property
    def frees(self) -> int:
        return sum(one.bytes for share in self.shares for _, one in share.titles)


def _told(one: Ordered) -> list[object]:
    return [one.id, one.bytes, one.files, one.plays]


def _digest(what: object) -> str:
    return hashlib.sha256(json.dumps(what).encode()).hexdigest()


def _ordered(run: _Pass, disk: LibraryDisk, candidate: Candidate, frees: int) -> Ordered | None:
    """*candidate* as it is this moment; None where its files are not all read in time."""
    paths = sorted(set(candidate.paths))
    stamps = stamps_now(disk.disk_key, paths)
    if stamps is None:
        return None
    media_id = candidate.media_item_id
    places = run.conn.execute(
        "SELECT username, rating_key, position_s, watched, updated_at FROM watch_progress"
        " WHERE media_item_id = ? ORDER BY username, rating_key",
        (media_id,),
    ).fetchall()
    # Played on Plex, by the one item or, of a season, by its episodes.
    ((played,),) = run.conn.execute(
        "SELECT MAX(viewed_at) FROM plex_plays"
        " WHERE rating_key = ? OR (show_rating_key = ? AND season_number = ?)",
        (media_id, candidate.show_rating_key, candidate.season_number),
    ).fetchall()
    dates = [str(candidate.untouched_at), str(candidate.watched_at)]
    return Ordered(
        media_id,
        _named(candidate),
        frees,
        _digest([disk.disk_key, candidate.size_bytes, paths, stamps]),
        _digest([dates, [list(place) for place in places], played]),
    )


def _fewest(room: _Room, chosen: Sequence[Candidate], need: int) -> list[Candidate]:
    """*chosen*, in line order, without those the rest makes *need* without, the first in line
    first. A show's later season is never left out while an earlier one goes."""
    kept = list(chosen)

    def needless(at: int) -> bool:
        show = kept[at].show_rating_key
        if show is not None and any(one.show_rating_key == show for one in kept[at + 1 :]):
            return False
        return sum(map(room.size, kept[:at] + kept[at + 1 :])) >= need

    while (at := next(filter(needless, range(len(kept))), None)) is not None:
        del kept[at]
    return kept


def _short_of_room(queue: Iterable[QueueItem]) -> set[str]:
    """The downloads of *queue* that are held for nothing but want of room."""
    return {
        item.ref
        for item in queue
        if item.status is QueueStatus.NEEDS_ATTENTION and item.attention == NO_ROOM
    }


def _needs(
    run: _Pass, disk: LibraryDisk, look: _Look, refs: Collection[str], held: Collection[str]
) -> _Plan:
    """What room is made for on *disk* for the downloads and releases *refs*: themselves first,
    and what else has yet to write there. Another that is *held* for want of room writes nothing
    until it has some; but a release is only fetched where there is room beside that too."""
    landings = look.incoming.landings
    ours = [one for one in landings if one.download_id in refs]
    beside = any(one.wish for one in ours)
    others = [
        one
        for one in landings
        if one.download_id not in refs and not one.wish and (beside or one.download_id not in held)
    ]
    return _Plan(disk.disk_key, run.keep_free, [*ours, *others])


def _all_seen(run: _Pass, refs: Collection[str]) -> bool:
    """Whether every disk *refs* are still to be written on can be told the room of. A title that
    went from one of two disks would go for nothing where the other has none."""
    uses = {**run.engine.still_to_write(), **{one.ref: use for one, use in run.engine.wishes()}}
    for use in (use for ref in refs for use in uses.get(ref) or () if use.left and use.passing):
        disk = _by_path(f"{use.folder}/-", run.disks)
        if disk is None or not disk.trusted or disk.pooled:
            return False
    return True


def _by_now(look: _Look, real: _Look) -> _Look:
    """*look*, the disk as it would be, by the space that is free there now. What went lately, or
    is still to be removed, of the *real* disk may be on its way, or be free already."""
    return replace(look, coming=0, stopped=max(look.stopped - real.stopped, 0))


# --- what a person is shown ------------------------------------------------------------------


def work_out(
    conn: sqlite3.Connection,
    media: TitleKey,
    refs: Collection[str],
    *,
    searched: bool,
    read_sessions: Callable[[], Sequence[PlexSession]],
    read_libraries: Callable[[], Mapping[str, str]],
    now: datetime | None = None,
) -> Shown:
    """The titles that would go for the downloads *refs* of *media*, each held for want of room,
    and with *searched* for the releases found for it that only room keeps out. Of several, those
    that fit in what may go. Reads the disks, Plex and the engine, and changes nothing.

    Raises:
        Refused: where no room can be made, or none need be.
        EngineUnavailable: while the download engine is not running.
    """
    if library_still_in_arr(conn):
        raise Refused("busy", "A library is being brought in. Try again when that is done.")
    if plex_server.is_another(conn):
        raise Refused("plex_unread", plex_server.trouble(conn) or "")
    now = now or now_utc()
    engine = current.engine()
    disks = remember_disks(conn, library_disks(conn), now, keep=False)
    cfg = read_eviction_config(conn)
    run = _Pass(conn, engine, disks, cfg, now, read_sessions, read_libraries, looks_only=True)
    if read_there(conn) is None and not engine.client_known():
        raise Refused(
            "disk_unknown",
            "mediaman is waiting for NZBGet to say what it still has on the disks."
            " Try again in a minute.",
        )
    key = notice_key(media)
    found = _foresee(conn, engine, disks, keep=False).by_disk
    doubted = {one.ref for each in engine.landing_by_disk().values() for one in each if one.unasked}
    wanted = [ref for ref in sorted(refs) if ref not in doubted]
    if searched:
        wishes = [one for each in found.values() for one in each.landings if one.wish]
        wanted += dict.fromkeys(one.download_id for one in wishes if one.key == key)
    if not wanted and doubted.intersection(refs):
        raise Refused(
            "not_sure",
            "What was downloaded may be another title’s, so nothing is removed to make room for it.",
        )
    on = [
        disk
        for disk in disks
        if disk.disk_key in found
        and any(one.download_id in wanted for one in found[disk.disk_key].landings)
    ]
    if not on:
        raise Refused(
            "disk_unknown",
            "mediaman can’t tell how much room it needs on which disk."
            + (" Look for it again first." if searched else ""),
        )
    if not _all_seen(run, wanted):
        raise Refused(
            "disk_unknown",
            "It also needs room on a disk mediaman can’t read right now, so nothing is removed.",
        )
    _refuse_disks(conn, on)
    looks: dict[str, _Look] = {}
    for disk in on:
        look = run.look(disk)
        if look is None:
            raise Refused("disk_unknown", f"{disk.name} can’t be read right now.")
        looks[disk.disk_key] = look
    queue = run.queue()
    playing = run.playing()
    if not playing.readable or run.guards is None or any(map(run.all_held, on)):
        raise Refused(
            "plex_unread", "Plex didn’t answer, so mediaman can’t tell what is being watched."
        )
    rooms = {
        disk.disk_key: _Room(
            run, disk, line_for(conn, disk, playing=playing, queue=queue, cfg=cfg, now=now)
        )
        for disk in on
    }

    def shares(covered: Collection[str]) -> tuple[Share, ...]:
        each = [
            _share(run, disk, looks[disk.disk_key], rooms[disk.disk_key], covered, held)
            for disk in on
        ]
        return tuple(share for share in each if share is not None)

    held = _short_of_room(queue)
    covered: list[str] = []
    goes: tuple[Share, ...] = ()
    lacking: Refused | None = None
    for ref in wanted:
        try:
            goes = shares([*covered, ref])
        except Refused as refused:
            if refused.code != "not_enough":
                raise
            lacking = lacking or refused
        else:
            covered.append(ref)
    if not covered and lacking:
        raise lacking
    if not goes:
        raise _room_now(run, on, looks, covered, held)
    title = next(
        one.title
        for look in looks.values()
        for one in look.incoming.landings
        if one.download_id in covered
    )
    return Shown(key, title, tuple(covered), goes, tuple(disks))


def _refuse_disks(conn: sqlite3.Connection, disks: Iterable[LibraryDisk]) -> None:
    ordered = {order.disk for order in read_orders(conn) if order.is_open}
    for disk in disks:
        if disk.disk_key in ordered:
            raise Refused("busy", f"Room is being made on {disk.name} already. Try again after.")
        if (_notice(conn, disk.disk_key) or ("", None))[0] == "stopped":
            raise Refused(
                "disk_stopped",
                f"What was removed from {disk.name} last gave no space back."
                " Have the disk checked again on the Storage tab first.",
            )


def _room_now(
    run: _Pass,
    disks: Iterable[LibraryDisk],
    looks: Mapping[str, _Look],
    refs: Collection[str],
    held: Collection[str],
) -> Refused:
    """Why nothing need go: there is room, or it is on its way, or a better copy nobody asked for
    holds it."""
    for disk in disks:
        look = looks[disk.disk_key]
        if _needs(run, disk, look, refs, held).short(look):
            return Refused(
                "room_now",
                "A better copy on its way holds the room it needs."
                " Stop that one, and this goes on by itself.",
            )
    return Refused("room_now", "There’s room for it now, or it’s on its way. It goes on by itself.")


def _share(
    run: _Pass,
    disk: LibraryDisk,
    look: _Look,
    room: _Room,
    refs: Collection[str],
    held: Collection[str],
) -> Share | None:
    """The titles that would go from *disk* for *refs*; None where none need."""
    plan = _needs(run, disk, look, refs, held)
    would_be = _take_back(run, look, plan.short, looks_only=True)
    need = plan.short(would_be)
    if not need:
        return None
    while chosen := room.choose(need, whole=True):
        chosen = _fewest(room, chosen, need)
        may_go = room.may_go(chosen)
        if may_go is None:
            raise Refused(
                "plex_unread", "Plex didn’t answer, so mediaman can’t tell what is being watched."
            )
        if not may_go:
            continue
        chosen = _fewest(room, chosen, need)
        titles = [(one, _ordered(run, disk, one, room.size(one))) for one in chosen]
        for candidate, ordered in titles:
            if ordered is None:
                room.stay(candidate)
        whole = [(candidate, ordered) for candidate, ordered in titles if ordered is not None]
        if len(whole) == len(titles):
            if sum(map(room.size, chosen)) < plan.short(_by_now(would_be, look)):
                raise Refused(
                    "busy",
                    f"What was removed from {disk.name} lately may not all be free yet."
                    " Try again in a few minutes.",
                )
            ours = [one for one in look.incoming.landings if one.download_id in refs]
            room_for = sum(max(one.at_once, one.bytes) for one in ours)
            stays = {one.id for one in would_be.incoming.landings}
            stops = {one.title for one in look.incoming.landings if one.id not in stays}
            return Share(disk, need, room_for, tuple(whole), tuple(sorted(stops)))
    frees = room.reclaimable()
    may = f"only {_size(frees)} there" if frees else "nothing there"
    raise Refused(
        "not_enough",
        f"It needs {_size(need)} more on {disk.name}, and {may} can be removed.",
        need=need,
        frees=frees,
    )


def _size(size: int) -> str:
    return format_bytes(size).replace(".0 ", " ")


def place(conn: sqlite3.Connection, shown: Shown, *, by: str, now: datetime) -> None:
    """Order that what was *shown* goes: the evictor's next pass begins it. Commits."""
    # With eviction off no pass may have kept them, and the room is kept on its own disk alone.
    remember_disks(conn, shown.disks, now)
    rest = unfinished(conn)
    before = {order.disk: rest.intersection(order.rest) for order in read_orders(conn)}
    with conn:
        for share in shown.shares:
            write_orders(
                conn,
                [
                    Order(
                        disk=share.disk.disk_key,
                        key=shown.key,
                        title=shown.title,
                        refs=shown.refs,
                        plan=shown.digest,
                        by=by,
                        at=now,
                        titles=tuple(one for _, one in share.titles),
                        start=share.need,
                        need=share.need,
                        room=share.room,
                        rest=tuple(sorted(before.get(share.disk.disk_key, ()))),
                    )
                ],
            )
            log_audit(
                conn,
                _DISK_AUDIT_ID + share.disk.disk_key,
                "room_asked",
                f"for:{shown.title}",
                actor=by,
            )


# --- carrying it out -------------------------------------------------------------------------


def carry_out(run: _Pass, orders: Iterable[Order]) -> None:
    """Remove what the *orders* name, as far as it is still needed and may go."""
    for each in by_press(orders):
        run.by = each[0].by
        _carry_out(run, each)
        run.by = None
        # What went for it is, to the rest of the pass, space on its way like any other.
        run.own.clear()


class _Waits(Exception):
    """Nothing can go for a press now. *why* is what does not answer, "" where it is only late."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


@dataclass
class _Work:
    """What one pass does of an order."""

    run: _Pass
    disk: LibraryDisk
    order: Order
    refs: Collection[str]
    plan: _Plan
    look: _Look
    room: _Room
    #: The disk before anything went this pass, what went since, and what a download that was
    #: cancelled gives back.
    start: _Look = field(init=False)
    back: int = 0
    #: The disk as it is: ``look`` is as it would be without the better copies that are to give up
    #: their room, until those are *taken* back.
    real: _Look = field(init=False)
    taken: bool = False
    #: Why each title that stays does, and which can be downloaded again, asked once a pass.
    stays: dict[str, str] = field(default_factory=dict)
    found: dict[str, bool] = field(default_factory=dict)
    ready: list[Candidate] | None = None

    def __post_init__(self) -> None:
        self.real = self.look
        self.look = self.start = self._as_it_would_be()

    def _as_it_would_be(self) -> _Look:
        if self.taken:
            return self.real
        return _take_back(self.run, self.real, self.plan.short, looks_only=True)

    @property
    def covers(self) -> bool:
        """Whether anything of the order's downloads still has to be written on the disk."""
        return any(one.download_id in self.refs for one in self.plan.landings)

    @property
    def need(self) -> int:
        """The bytes still short, by the start as well: while the space of what went is late, only
        that tells of it."""
        if not self.covers:
            return 0
        short = min(self.plan.short(self.start) - self.back, self.plan.short(self.look))
        return max(short, 0)

    @property
    def left(self) -> int:
        """The bytes short of what is free by now, whatever is on its way."""
        return self.plan.short(self.look.unanswered.as_it_is) if self.covers else 0

    @property
    def is_late(self) -> bool:
        """Whether the titles that may go are enough only with space that may be on its way, or
        be counted twice."""
        have = sum(map(self.room.size, self.ready or ())) if self.need else 0
        return self.covers and have < self.plan.short(_by_now(self.look, self.real))

    def see(self, look: _Look | None) -> None:
        if look is None:
            raise _Waits("disk")
        self.back += self.plan.look_again(look)
        self.real = look
        self.look = self._as_it_would_be()

    def take_back(self) -> bool:
        """Stop the better copies that hold the room, now that a title is to go; whether there
        was any. Nothing has gone yet."""
        before, self.taken = self.look is not self.real, True
        if before:
            self.look = self.start = _take_back(self.run, self.real, self.plan.short)
            self.plan.look_again(self.look)
            self.back = 0
        return before


def _carry_out(run: _Pass, orders: list[Order]) -> None:
    """Carry out *orders*, those of one press: no title goes from any of their disks unless what
    was shown can still make the room on each."""
    conn = run.conn
    if any(order.going and _disk_of(run, order) is None for order in orders):
        # Whether that title went is not known, and looking for its files could hang.
        hold(conn, orders, "disk", run.now)
        return
    orders = _after_a_crash(conn, orders, run.time())
    held = _short_of_room(run.queue())
    # Releases that wait for room are of the queue only as long as they do.
    waiting = held | {one.ref for one, _ in run.engine.wishes()}
    refs = [ref for ref in orders[0].refs if ref in waiting]
    if not refs:
        # It goes on by itself, or nobody wants it any more.
        if unfinished(conn).isdisjoint(one for order in orders for one in order.rest):
            forget_orders(conn, orders)
        else:
            end_orders(conn, orders, run.time())
        return
    works: list[_Work] = []
    try:
        for order in orders:
            works.append(_begin(run, order, refs, held))
        rest = [_begin(run, order, refs, held) for order in _elsewhere(run, orders, refs)]
        if not any(work.covers for work in works):
            raise _Waits("client")
        if _is_stopped([*works, *rest]) or not _remove(run, [*works, *rest]):
            logger.info("eviction: the room asked for %s is not all made", orders[0].title)
            ended = [_told_short(work) for work in works]
            also = sum(work.need for work in rest)
            ended[0] = replace(ended[0], need=ended[0].need + also)
            end_orders(conn, ended, run.time(), "stayed")
            return
    except _Waits as waits:
        now = {work.order.disk: work.order for work in works}
        if not waits.why:
            save_orders(
                conn, [replace(work.order, need=work.left, held=None, waits="") for work in works]
            )
        else:
            hold(conn, [now.get(order.disk, order) for order in orders], waits.why, run.now)
        return
    done = [replace(work.order, need=work.left, held=None, waits="") for work in works]
    if any(order.need for order in done):
        save_orders(conn, done)
        return
    end_orders(conn, done, run.time())
    if run.cfg.mode == "off":
        for order in done:
            save_watch(conn, order.disk, None)  # nothing more goes that it would hold back


def _elsewhere(run: _Pass, orders: Sequence[Order], refs: Collection[str]) -> list[Order]:
    """An order of no title for each other disk that *refs* are to be written on: it had room as
    the others were pressed for, and nothing may go for them where it has none now."""
    by_disk = _foresee(run.conn, run.engine, run.disks).by_disk
    there = {
        key
        for key, found in by_disk.items()
        if any(one.download_id in refs for one in found.landings)
    }
    return [
        replace(orders[0], disk=key, titles=(), start=0, need=0, gone=(), freed=0, going="")
        for key in sorted(there - {order.disk for order in orders})
    ]


def _disk_of(run: _Pass, order: Order) -> LibraryDisk | None:
    """The disk of *order*, None while it does not answer."""
    found = (d for d in run.disks if d.disk_key == order.disk and d.trusted and not run.hangs(d))
    return next(found, None)


def _begin(run: _Pass, order: Order, refs: Collection[str], held: Collection[str]) -> _Work:
    """The work on *order*, its disk looked at. Raises _Waits where that cannot be."""
    disk = _disk_of(run, order)
    look = run.look(disk) if disk else None
    if disk is None or look is None or not _all_seen(run, refs):
        raise _Waits("disk")
    if (
        run.cfg.mode == "off"
        and (watch := read_watch(run.conn, order.disk))
        and abs(run.time() - watch.since) >= LASTS
    ):
        save_watch(run.conn, order.disk, None)  # nobody has followed that space since
    return _Work(
        run, disk, order, refs, _needs(run, disk, look, refs, held), look, _Room(run, disk, [])
    )


def _is_stopped(works: Iterable[_Work]) -> bool:
    """Whether the space of what went from a disk before, and that is still needed, has not come
    back. Raises _Waits while that cannot be told."""
    stopped = late = False
    for work in works:
        run, key = work.run, work.order.disk
        space, evicted = run.late_space(work.disk, work.look)
        before = _notice(run.conn, key)
        told = before is not None and before[0] == "stopped"
        if space == "missing" and not told:
            _stop(run, work.disk, work.look, evicted, before)
        if (space == "missing" or told) and work.need:
            stopped = True
            work.stays = dict.fromkeys((one.id for one in work.order.left), _NOT_BACK)
        late = late or (space == "unsure" and work.need > 0)
    if late and not stopped:
        raise _Waits("")
    return stopped


def _remove(run: _Pass, works: Sequence[_Work]) -> bool:
    """Remove the titles of *works* one by one, looking at all of them again before each, until
    every disk has the room; False once what is left could not make it on one of them."""
    while True:
        asked = sum(len(work.found) for work in works)
        for work in works:
            work.ready = _ready(run, work) if work.need else None
        if asked != sum(len(work.found) for work in works):
            continue  # finding copies takes minutes, in which any title may have changed
        for work in works:
            work.see(run.look(work.disk))
        short = [work for work in works if work.need]
        if any(work.ready is None for work in short):
            continue  # it has come to need room since
        if any(sum(map(work.room.size, work.ready or ())) < work.need for work in short):
            return False
        held = [work.take_back() for work in works]
        if any(held):
            continue  # one may have been past stopping
        if not short:
            return True
        if any(work.is_late for work in works):
            # Until it is there, or no longer waited for: it may never come, and then what goes
            # now, be it from another disk, goes for nothing.
            raise _Waits("")
        _remove_next(run, short[0])
        for work in works:
            # The time for the rest of them begins anew, on the other disk too.
            work.order = replace(work.order, moved=short[0].order.moved)


def _remove_next(run: _Pass, work: _Work) -> None:
    """Remove the next title of *work* there is still need of."""
    conn, need, room = run.conn, work.need, work.room
    candidate = _fewest(room, work.ready or (), need)[0]
    work.order = replace(work.order, going=candidate.media_item_id, need=need, held=None, waits="")
    save_orders(conn, [work.order])
    short = work.plan.short(work.start)
    try:
        freed, after = _go(run, work.disk, work.look, candidate, work.plan, short)
    except DiskHangs:
        # What is left of it goes once the disk answers, whatever becomes of the order.
        work.order = replace(work.order, rest=(*work.order.rest, candidate.media_item_id))
        save_orders(conn, [work.order])
        raise _Waits("disk") from None
    if freed is None:
        room.stay(candidate)
        work.stays.setdefault(candidate.media_item_id, _CANNOT_GO)
        work.order = replace(work.order, going="")
    else:
        work.back += freed
        work.order = _went(work.order, freed, run.time())
        if _part_of(conn, candidate.media_item_id) is not None:
            work.order = replace(work.order, rest=(*work.order.rest, candidate.media_item_id))
    work.order = replace(work.order, need=work.need)
    save_orders(conn, [work.order])
    work.see(after)


def _went(order: Order, freed: int, now: datetime) -> Order:
    gone = (*order.gone, order.going)
    return replace(order, going="", gone=gone, freed=order.freed + freed, moved=now)


def _after_a_crash(conn: sqlite3.Connection, orders: Iterable[Order], now: datetime) -> list[Order]:
    """*orders* with the title a crash came upon as it was being removed told as gone, where it
    is."""
    found = [_settled(conn, order, now) if order.going else order for order in orders]
    save_orders(conn, found)
    return found


def _settled(conn: sqlite3.Connection, order: Order, now: datetime) -> Order:
    # rationale: the condition is fixed SQL; the id is bound
    there = conn.execute(
        f"SELECT 1 FROM media_items WHERE id = ? AND {not_evicted()}",  # nosec B608
        (order.going,),
    ).fetchone()
    if there:
        gone = _part_of(conn, order.going)
        if not gone:
            return replace(order, going="")
        return replace(_went(order, gone, now), rest=(*order.rest, order.going))
    frees = sum(one.bytes for one in order.titles if one.id == order.going)
    return _went(order, frees, now)


def _part_of(conn: sqlite3.Connection, media_id: str) -> int | None:
    """The bytes that went of a title whose removal is not finished; None where none is lined
    up."""
    for action_id in fetch_eviction_ids(conn):
        row = fetch_deletion(conn, action_id)
        if row is not None and row.media_item_id == media_id:
            files = {os.path.normpath(path) for path in tracked_paths(row) or ()}
            return sum(
                one.bytes
                for one in removals(conn)
                if os.path.normpath(one.path) in files and not os.path.lexists(one.path)
            )
    return None


def _told_short(work: _Work) -> Order:
    """The order of *work* with the bytes still missing, and which of its titles stay, and why."""
    stays = tuple((one.name, work.stays[one.id]) for one in work.order.left if one.id in work.stays)
    return replace(work.order, need=work.need, kept_back=stays)


def _ready(run: _Pass, work: _Work) -> list[Candidate]:
    """Those of the titles of *work* that may go this moment, each still as it was shown; its
    ``stays`` gets why each other one stays. Raises _Waits when what plays, or what the guards
    need, cannot be told."""
    conn, disk, order, room = run.conn, work.disk, work.order, work.room
    stays, found = work.stays, work.found
    while True:
        playing = run.playing()
        if not playing.readable or run.guards is None or run.all_held(disk):
            raise _Waits("plex")
        line = {
            one.media_item_id: one
            for one in line_for(
                conn, disk, playing=playing, queue=run.queue(), cfg=run.cfg, now=run.time()
            )
        }
        ready: list[Candidate] = []

        def stay(candidate: Candidate, why: str) -> None:
            stays.setdefault(candidate.media_item_id, why)
            room.stay(candidate)

        for one in order.left:
            candidate = line.get(one.id)
            if candidate is None:
                stays.setdefault(one.id, _REMOVED)
            elif not candidate.evictable:
                why = _STAYS.get(candidate.reason or "") or _STAYS.get(candidate.status)
                stay(candidate, why or _CANNOT_GO)
            elif not found.get(one.id, True):
                stay(candidate, _NO_COPY)
            elif not room.open(candidate):
                stays.setdefault(one.id, _LATER_STAYS)
            else:
                ready.append(candidate)
        unasked = [one for one in ready if one.media_item_id not in found]
        if run.cfg.evict_only_recoverable and unasked:
            for candidate in unasked:
                found[candidate.media_item_id] = check_now(conn, candidate.media_item_id).found
            continue  # that takes a while, in which any of them may have changed
        if room.may_go(ready) is None:
            raise _Waits("plex")
        shown = {one.id: one for one in order.titles}
        for candidate in ready:
            then = shown[candidate.media_item_id]
            now = _ordered(run, disk, candidate, room.size(candidate))
            if not room.open(candidate):
                itself = candidate.media_item_id in room.done
                stays.setdefault(candidate.media_item_id, _CANNOT_GO if itself else _LATER_STAYS)
            elif now is None or (now.files, now.bytes) != (then.files, then.bytes):
                stay(candidate, _CHANGED)
            elif now.plays != then.plays:
                stay(candidate, _WATCHED)
        return [one for one in ready if room.open(one)]
