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
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from mediaman.domain.engine import current
from mediaman.domain.engine.api import NO_ROOM, QueueItem, QueueStatus, TitleKey
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.copies import check_now
from mediaman.domain.eviction.disks import LibraryDisk, library_disks, remember_disks, stamps_now
from mediaman.domain.eviction.incoming import notice_key
from mediaman.domain.eviction.line import Candidate, line_for
from mediaman.domain.eviction.orders import (
    LASTS,
    Order,
    Ordered,
    end_order,
    forget_order,
    hold,
    read_orders,
    save_order,
)
from mediaman.domain.eviction.removed import read_there, read_watch, save_watch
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
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_eviction_ids
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.audit import log_audit
from mediaman.shared.evicted import not_evicted
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc

logger = logging.getLogger(__name__)

_REMOVED = "it was removed meanwhile"
_CHANGED = "it changed meanwhile"
_WATCHED = "it was watched meanwhile"
_LATER_STAYS = "a later season of it stays"
_NO_COPY = "no copy of it can be found to download again"
_CANNOT_GO = "it can’t be removed now"
_NOT_BACK = "the space of what went before it hasn’t come back"
#: Why a title that was shown stays, by its status in the line, or the reason of that status.
_STAYS = {
    "kept": "it was kept meanwhile",
    "playing": "it’s playing",
    "downloading": "another copy of it is on its way",
    "arrived_today": "something of it has just come",
    "unreadable": "its files or dates can’t be read",
    "outside_folders": "mediaman may not delete it there",
    "hardlinked": "its files are linked elsewhere",
    "shared_file": "another title uses its files",
    "later_season_stays": _LATER_STAYS,
    "none_found": _NO_COPY,
}


class Refused(Exception):
    """No room can be made at a press. *code* is one of: not_enough, room_now, busy, disk_stopped,
    disk_unknown, not_moved_in, plex_unread. *need* and *frees* are told of not_enough."""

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
    titles: tuple[tuple[Candidate, Ordered], ...]


@dataclass(frozen=True)
class Shown:
    """What a person is shown before they press."""

    key: str
    title: str
    refs: tuple[str, ...]
    shares: tuple[Share, ...]

    @property
    def digest(self) -> str:
        """The same only while the same titles would go for it, each as it was."""
        return _digest(
            [
                self.key,
                [[s.disk.disk_key, [_told(one) for _, one in s.titles]] for s in self.shares],
            ]
        )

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
        raise Refused(
            "not_moved_in", "Bring the library over from Sonarr and Radarr first, under Settings."
        )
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
    wanted = [ref for ref in sorted(refs) if ref]
    if searched:
        wishes = [one for each in found.values() for one in each.landings if one.wish]
        wanted += dict.fromkeys(one.download_id for one in wishes if one.key == key)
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
    return Shown(key, title, tuple(covered), goes)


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
    need = plan.short(_take_back(run, look, plan.short))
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
            return Share(disk, need, tuple(whole))
    frees = room.reclaimable()
    may = f"only {_size(frees)} there may go" if frees else "nothing there may go"
    raise Refused(
        "not_enough",
        f"It needs {_size(need)} more on {disk.name}, and {may}.",
        need=need,
        frees=frees,
    )


def _size(size: int) -> str:
    return format_bytes(size).replace(".0 ", " ")


def place(conn: sqlite3.Connection, shown: Shown, *, by: str, now: datetime) -> None:
    """Order that what was *shown* goes: the evictor's next pass begins it. Commits."""
    with conn:
        for share in shown.shares:
            save_order(
                conn,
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
                ),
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
    for order in orders:
        disk = next((d for d in run.disks if d.disk_key == order.disk), None)
        if disk is None or not disk.trusted:
            hold(run.conn, [order], "disk", run.now)
        else:
            _carry_out(run, disk, order)
        # What went for it is, to the rest of the pass, space on its way like any other.
        run.own.clear()


def _carry_out(run: _Pass, disk: LibraryDisk, order: Order) -> None:
    conn, key = run.conn, disk.disk_key
    queue = run.queue()
    held = _short_of_room(queue)
    # Releases that wait for room are of the queue only as long as they do.
    waiting = held | {one.ref for one, _ in run.engine.wishes()}
    refs = [ref for ref in order.refs if ref in waiting]
    order = _after_a_crash(conn, order)
    if not refs:
        # It goes on by itself, or nobody wants it any more.
        forget_order(conn, order)
        return
    look = run.look(disk)
    if look is None:
        hold(conn, [order], "disk", run.now)
        return
    plan = _needs(run, disk, look, refs, held)
    if not _covers(plan, refs):
        hold(conn, [order], "client", run.now)
        return
    if (
        run.cfg.mode == "off"
        and (watch := read_watch(conn, key))
        and abs(run.time() - watch.since) >= LASTS
    ):
        save_watch(conn, key, None)  # nobody has followed that space since
    late, evicted = run.late_space(disk, look)
    before = _notice(conn, key)
    stopped = before is not None and before[0] == "stopped"
    if late == "missing" and not stopped:
        _stop(run, disk, look, evicted, before)
    if (late == "missing" or stopped) and plan.short(look):
        _end_short(run, order, plan.short(look), dict.fromkeys(_ids(order), _NOT_BACK))
        return
    if late == "unsure":
        return
    look = _take_back(run, look, plan.short)
    start = look
    short_at_start = plan.short(start)
    # What went this pass, and what a download that was cancelled gives back.
    back = 0
    room = _Room(run, disk, [])
    stays: dict[str, str] = {}
    found: dict[str, bool] = {}
    # By the start as well: while the space of what went is late, only that tells of it.
    while need := max(min(plan.short(start) - back, plan.short(look)), 0):
        ready = _ready(run, disk, order, room, stays, found)
        if ready is None:
            hold(conn, [order], "plex", run.now)
            return
        if sum(map(room.size, ready)) < need:
            _end_short(run, order, need, stays)
            return
        # Finding copies can take minutes, in which its download may have been cancelled.
        now = run.look(disk)
        if now is None:
            hold(conn, [order], "disk", run.now)
            return
        look = now
        back += plan.look_again(look)
        if not _covers(plan, refs):
            break
        need = max(min(plan.short(start) - back, plan.short(look)), 0)
        if not need:
            break
        candidate = _fewest(room, ready, need)[0]
        order = replace(order, going=candidate.media_item_id, need=need, held=None)
        _save(conn, order)
        freed, after = _go(run, disk, look, candidate, plan, short_at_start)
        if freed is None:
            room.stay(candidate)
            stays.setdefault(candidate.media_item_id, _CANNOT_GO)
            order = replace(order, going="")
        else:
            back += freed
            order = _went(order, freed)
        _save(conn, order)
        if after is None:
            hold(conn, [order], "disk", run.now)
            return
        look = after
        back += plan.look_again(look)
    left = plan.short(look.unanswered.as_it_is)
    if not _covers(plan, refs):
        left = 0
    if left or _unfinished(conn, order):
        _save(conn, replace(order, need=left, held=None))
        return
    end_order(conn, replace(order, need=0), run.time())
    if run.cfg.mode == "off":
        save_watch(conn, key, None)  # nothing more goes that it would hold back


def _ids(order: Order) -> list[str]:
    return [one.id for one in order.left]


def _save(conn: sqlite3.Connection, order: Order) -> None:
    with conn:
        save_order(conn, order)


def _went(order: Order, freed: int) -> Order:
    return replace(order, going="", gone=(*order.gone, order.going), freed=order.freed + freed)


def _after_a_crash(conn: sqlite3.Connection, order: Order) -> Order:
    """*order* with the title a crash came upon as it was being removed told as gone, where it
    is."""
    if not order.going:
        return order
    # rationale: the condition is fixed SQL; the id is bound
    there = conn.execute(
        f"SELECT 1 FROM media_items WHERE id = ? AND {not_evicted()}",  # nosec B608
        (order.going,),
    ).fetchone()
    frees = sum(one.bytes for one in order.titles if one.id == order.going)
    order = replace(order, going="") if there else _went(order, frees)
    _save(conn, order)
    return order


def _covers(plan: _Plan, refs: Collection[str]) -> bool:
    """Whether anything of *refs* still has to be written on the plan's disk."""
    return any(one.download_id in refs for one in plan.landings)


def _unfinished(conn: sqlite3.Connection, order: Order) -> bool:
    """Whether part of a title that went is still there, for a later pass to finish."""
    lined_up = fetch_eviction_ids(conn)
    marks = ",".join("?" * len(lined_up))
    # rationale: only "?" placeholders are interpolated; every value is bound
    rows = conn.execute(
        f"SELECT media_item_id FROM scheduled_actions WHERE id IN ({marks})",  # nosec B608
        lined_up,
    )
    return any(row[0] in order.gone for row in rows)


def _end_short(run: _Pass, order: Order, need: int, stays: Mapping[str, str]) -> None:
    """End *order* with *need* bytes still missing, and say which of its titles stay, and why."""
    logger.info("eviction: the room asked for %s is not all made", order.title)
    kept_back = [(one.name, stays[one.id]) for one in order.left if one.id in stays]
    end_order(run.conn, replace(order, need=need), run.time(), "stayed", kept_back)


def _ready(
    run: _Pass,
    disk: LibraryDisk,
    order: Order,
    room: _Room,
    stays: dict[str, str],
    found: dict[str, bool],
) -> list[Candidate] | None:
    """Those of the order's titles that may go this moment, each still as it was shown; *stays*
    gets why each other one stays. *found* holds which can be downloaded again, asked once a
    pass. None when what plays, or what the guards need, cannot be told."""
    conn = run.conn
    while True:
        playing = run.playing()
        if not playing.readable or run.guards is None or run.all_held(disk):
            return None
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
            return None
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
