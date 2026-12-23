"""Which downloads wait for room on their disk, as every page tells it.

A download waits for room, or has room made for it, where the evictor's notice says it is
making that room, or will once a new day's limit allows it, or, with no notice of it, where it
is held for want of room and eviction is on and makes room on its title's disk. It is then told
as importing: it carries on by itself. One held for want of room that none is coming for needs
attention, and is imported by itself once there is room. What an admin pressed to have removed for
it (``eviction.orders``) is such room on its way, whether eviction is on or off. Either way a
person may have another copy fetched, a smaller one, or stop it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import NamedTuple

from mediaman.domain.downloads.format._parsing import normalise_for_match
from mediaman.domain.downloads.format._types import DownloadItem
from mediaman.domain.engine.api import NO_ROOM, Engine, EngineError, TitleKey
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.disks import LibraryDisk, disk_name, known_disks, library_disks
from mediaman.domain.eviction.incoming import _by_path, notice_key, room_is_made_on
from mediaman.domain.eviction.line import GB, limit_stopped
from mediaman.domain.eviction.orders import Order, read_orders
from mediaman.domain.eviction.removed import WAITS_FOR
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc

WAITING = "waiting"
MAKING_ROOM = "making_room"
_LABELS = {WAITING: "Waiting for space", MAKING_ROOM: "Making room"}


def label(making: bool) -> str:
    """What is said of a wait for room; *making* where titles are going for it now."""
    return _LABELS[MAKING_ROOM if making else WAITING]


def is_making(room: Mapping[str, object]) -> bool:
    """Whether titles are going now for what *room*, as ``Space.room`` tells it, is of."""
    return not room.get("waits") and (room.get("togo") is not None or bool(room.get("titles")))


# The notices of the evictor that are about a download.
_NOTICES = frozenset({"waiting", "limit", "making_room"})
# A download on its way that a notice of the evictor may name; one being fetched says that instead.
_ON_ITS_WAY = frozenset({"queued", "almost_ready"})

#: What is said of a download held for want of room that nothing makes room for.
NO_ROOM_WORDS = "There’s no room on the disk for it"
IMPORTS_ITSELF = "It’s added by itself once there is room"
#: Where an admin puts right a library's folder, undoes a keep, and allows more or has a disk
#: checked again.
_LIBRARIES = "/settings#setg-libraries"
_KEPT = "/?all=library&type=kept"
_STORAGE = "/storage"


class DiskLine(NamedTuple):
    """A line of Activity about eviction on a disk."""

    #: The download it is about, as its notice keys it.
    key: str | None
    line: str
    why: str
    needs_you: bool
    #: Where an admin puts it right, or "".
    to: str = ""
    #: The words of the way to the titles the line only counts, or "".
    see_all: str = ""
    #: "making_room", "waiting", "limit", "stopped", "cannot_tell" or "held_back".
    kind: str = ""
    #: The title it is about, or the disk where eviction has stopped; "" where it names none.
    name: str = ""
    #: The keys of the titles it says all there is to say of, by name or as a count.
    titles: tuple[str, ...] = ()


class _Notice(NamedTuple):
    disk: str
    kind: str
    need: int | None
    title: str
    #: The kind and TMDB id it is for; None in a notice written without them.
    key: str | None
    detail: str | None = None
    since: str | None = None
    reclaimable: int | None = None
    #: The size of what would go, whole titles, when it is over a whole day's limit.
    next_bytes: int | None = None


def _listed(
    disk: str, raw: str | None, reclaimable: int | None, next_bytes: int | None
) -> list[_Notice]:
    """The other downloads a disk's notice lists as waiting, each as a notice of its own."""
    try:
        held = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(held, list):
        return []
    return [
        _Notice(
            disk,
            h["kind"],
            h.get("need"),
            h["title"],
            h.get("key"),
            reclaimable=reclaimable,
            next_bytes=next_bytes if h["kind"] == "limit" else None,
        )
        for h in held
        if isinstance(h, dict) and h.get("kind") in _NOTICES and isinstance(h.get("title"), str)
    ]


def limit_goes_on(need: int | None, next_bytes: int | None, daily_limit_gb: int) -> bool:
    """Whether what today's limit holds back goes on by itself: a whole day's limit is enough,
    for what is needed and for the next title to go."""
    return max(need or 0, next_bytes or 0) <= daily_limit_gb * GB


def disk_state(notice: str | None, *, trusted: bool, limit_reached: bool) -> str:
    """What holds eviction on a disk, told the same by the Storage tab and Activity: untrusted,
    else the kind of the disk's *notice* (stopped, waiting, making_room or limit), else limit
    where today's is used up, else ok. A wait stays one then: allowing more would not end it."""
    if not trusted or notice == "untrusted":
        return "untrusted"
    if notice in ("stopped", WAITING, MAKING_ROOM, "limit"):
        return notice
    return "limit" if limit_reached else "ok"


class Space:
    """The one rule of who waits for room, for one build of a page: what it takes to tell is
    read at most once, and only when a download asks for it."""

    def __init__(
        self, conn: sqlite3.Connection, engine: Engine, *, hints: bool = False, stored: bool = False
    ) -> None:
        self._conn = conn
        self._engine = engine
        # Whether anyone is shown how much room on which disk.
        self._hints = hints
        # Whether the disks are taken as the evictor last read them: a poll must not read one.
        self._stored = stored

    @cached_property
    def _notices(self) -> list[_Notice]:
        rows = self._conn.execute(
            "SELECT disk_key, kind, need_bytes, for_title, for_key, detail, updated_at,"
            " reclaimable_bytes, next_bytes, held FROM eviction_notices"
            " WHERE kind IN ('waiting', 'limit', 'making_room') ORDER BY disk_key"
        ).fetchall()
        notices: list[_Notice] = []
        for row in rows:
            if row[3]:
                notices.append(_Notice(*row[:9]))
            notices += _listed(row[0], row[9], row[7], row[8])
        return notices

    @cached_property
    def _orders(self) -> dict[str, list[Order]]:
        """What was pressed to be removed, by the title it makes room for."""
        found: dict[str, list[Order]] = {}
        for order in read_orders(self._conn):
            found.setdefault(order.key, []).append(order)
        return found

    def _ordered(self, key: TitleKey | None) -> list[Order]:
        return self._orders.get(notice_key(key), []) if key else []

    @cached_property
    def _pressed(self) -> dict[str, _Notice]:
        """By title, the notice of the room being made for it as somebody pressed for that."""
        found = {}
        for key, ordered in self._orders.items():
            if going := [order for order in ordered if order.is_open]:
                first, need = going[0], sum(order.need for order in going)
                since = min(order.at for order in going).isoformat()
                found[key] = _Notice(
                    first.disk, MAKING_ROOM, need, first.title, key, f"for:{first.title}", since
                )
        return found

    def _made(self, key: TitleKey | None) -> bool:
        """Whether the room pressed for is there, and the title goes on by itself."""
        ordered = self._ordered(key)
        return bool(ordered) and all(order.goes_on(now_utc()) for order in ordered)

    @cached_property
    def _disks(self) -> list[LibraryDisk]:
        return known_disks(self._conn) if self._stored else library_disks(self._conn)

    @cached_property
    def _config(self) -> EvictionConfig:
        return read_eviction_config(self._conn)

    @cached_property
    def _room_is_made(self) -> bool:
        return self._config.mode == "on" and not library_still_in_arr(self._conn)

    @cached_property
    def _folders(self) -> dict[str, str]:
        """The title folder of each active download, by its ref."""
        try:
            by_root = self._engine.landing_by_disk()
        except EngineError:
            return {}
        return {landing.ref: landing.folder for items in by_root.values() for landing in items}

    @cached_property
    def _stopped(self) -> set[str]:
        """The disks eviction stopped on."""
        rows = self._conn.execute("SELECT disk_key FROM eviction_notices WHERE kind = 'stopped'")
        return {row[0] for row in rows}

    def _coming(self, notice: _Notice) -> bool:
        """Whether the room *notice* tells of is coming: the evictor is making it, or today's
        limit alone holds it back and a whole day's limit is enough, for what is needed and
        for the next title to go. A notice that waits is one the evictor cannot cover."""
        if notice.kind == MAKING_ROOM:
            return True
        return notice.kind == "limit" and limit_goes_on(
            notice.need, notice.next_bytes, self._config.daily_limit_gb
        )

    def _notice_for(self, key: TitleKey | None, title: str) -> _Notice | None:
        """The notice of the title; of several, one that has no room coming."""
        ours = notice_key(key) if key else None
        name = normalise_for_match(title)
        found = [n for n in self._notices if n.key and n.key == ours] or [
            n for n in self._notices if not n.key and normalise_for_match(n.title) == name
        ]
        return min(found, key=self._coming, default=None)

    def may_remove(self, key: TitleKey) -> bool:
        """Whether older titles may be removed to make room for a copy of the title *key*."""
        disk = self._disk_of(key)
        return (
            self._room_is_made
            and disk is not None
            and disk.disk_key not in self._stopped
            and not disk.pooled
        )

    def _makes_room_for(self, ref: str) -> bool:
        """Whether eviction is on and makes room on the disk the download *ref* lands on."""
        if not self._room_is_made or not (folder := self._folders.get(ref)):
            return False
        # Matched among all the disks first: with the stopped one left out, another whose
        # folder ends the same way would be taken for it.
        disk = _by_path(folder, self._disks)
        return (
            disk is not None
            and disk.disk_key not in self._stopped
            and room_is_made_on(folder, self._disks)
        )

    def room(self, key: TitleKey, title: str, ref: str, size: int = 0) -> dict[str, object]:
        """What the download or search *ref* of the title *key* needs of which disk, as far as
        the evictor's notice tells: the disk's name, the bytes it needs and, while room is made
        for it, those still to go; each None when not known. *size* is that of a copy that is
        fetched only once there is room for it: with no notice of it, that tells what it needs.
        With what a person pressed to have
        removed for it: how much of that room is made, or why it was not all made."""
        if (ordered := self._ordered(key)) and (told := self._told(ordered)):
            return told
        notice = self._notice_for(key, title)
        disk = notice.disk if notice else None
        if disk is None and (folder := self._folders.get(ref)):
            found = _by_path(folder, self._disks)
            disk = found.disk_key if found else None
        need = notice.need if notice else None
        if notice is None and size and (found := self._disk_of(key)):
            # Imported where used: with downloads off no engine code is loaded.
            from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES

            disk = found.disk_key
            keep = self._config.keep_free_gb * GB if self._config.mode == "on" else 0
            need = max(size + max(keep, MIN_FREE_AFTER_BYTES) - found.free_bytes, 0) or None
        making = notice is not None and notice.kind == MAKING_ROOM
        return {
            "disk": disk_name(disk, self._disks) if disk else None,
            "need": need,
            "togo": need if making else None,
            "share": None,
            "said": None,
        }

    def _disk_of(self, key: TitleKey) -> LibraryDisk | None:
        """The disk of the title's library, where it can be read."""
        try:
            title = self._engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        except EngineError:
            return None
        disk = _by_path(title.folder, self._disks) if title and title.folder else None
        return disk if disk is not None and disk.trusted else None

    def _told(self, ordered: Sequence[Order]) -> dict[str, object] | None:
        """What *ordered*, all of one title, says of its room; None once that is past."""
        going = [order for order in ordered if order.is_open]
        short = [order for order in ordered if order.said]
        if going or all(order.goes_on(now_utc()) for order in ordered):
            start, togo = sum(o.start for o in ordered), sum(o.need for o in going)
            of = (going or list(ordered))[0]
            return {
                "disk": disk_name(of.disk, self._disks),
                "need": start,
                "togo": togo if going else None,
                "share": round(100 * max(start - togo, 0) / start) if start else 100,
                "said": None,
                "titles": [one.name for order in going for one in order.left],
                "waits": next((order.waits for order in going if order.waits), ""),
            }
        if not short:
            return None
        left = sum(len(order.left) - len(order.kept_back) for order in short)
        return {
            "disk": " and ".join(disk_name(order.disk, self._disks) for order in short),
            "need": sum(order.need for order in short),
            "togo": None,
            "share": None,
            "said": short[0].said,
            "gone": [one for order in short for one in order.gone],
            "freed": sum(order.freed for order in short),
            "rest": left > 0,
            "kept_back": [
                {"title": title, "why": why} for order in short for title, why in order.kept_back
            ],
        }

    def waits(self, key: TitleKey, title: str, ref: str) -> bool:
        """Whether the download *ref*, held for want of room, waits for room that is on its way."""
        if notice_key(key) in self._pressed or self._made(key):
            return True
        notice = self._notice_for(key, title)
        return self._makes_room_for(ref) if notice is None else self._coming(notice)

    def mark(self, item: DownloadItem, key: TitleKey | None, refs: Sequence[str]) -> None:
        """Tell *item*, the download or downloads *refs* of the title *key*, how it stands for
        room: ``space`` says which wait it is in, ``attention_hint`` how much on which disk
        and, where none is coming, what an admin can do, and ``held_for_room`` that another
        copy of it may be asked for."""
        held = item["state"] == "needs_attention" and item["attention"] == NO_ROOM
        if not held and item["state"] not in _ON_ITS_WAY:
            return
        # What is not held goes on already, whatever is removed for it.
        pressed = self._pressed.get(notice_key(key)) if held and key else None
        notice = pressed or self._notice_for(key, item["title"])
        if held:
            item["held_for_room"] = True
        if held and notice is not None and notice.kind != MAKING_ROOM and self._made(key):
            notice = None
        if notice is not None and self._coming(notice):
            kind = MAKING_ROOM if notice.kind == MAKING_ROOM else WAITING
        elif (
            notice is None
            and held
            and (self._made(key) or any(self._makes_room_for(ref) for ref in refs))
        ):
            kind = WAITING
        else:
            if held:
                item["attention"] = NO_ROOM_WORDS
                item["stopped"] = IMPORTS_ITSELF
                item["attention_hint"] = self._to_do(notice) if self._hints else ""
            return
        item["state"] = "almost_ready"
        item["state_label"] = _LABELS[kind]
        item["space"] = kind
        item["attention"] = ""
        item["attention_hint"] = self._hint(notice) if notice and self._hints else ""
        item["stopped"] = ""

    def disk_lines(self) -> list[DiskLine]:
        """What eviction is at on each disk, and what room is made as an admin pressed for it,
        for Activity."""
        said = [self._disk_line(notice) for notice in self._pressed.values()]
        if not self._room_is_made:
            return said
        rows = self._conn.execute(
            "SELECT disk_key, kind, need_bytes, for_title, for_key, next_bytes, held, detail"
            " FROM eviction_notices ORDER BY disk_key"
        ).fetchall()
        disks = {d.disk_key: d for d in self._disks}
        noticed = set()
        for disk_key, kind, need, title, key, next_bytes, held, detail in rows:
            if detail in WAITS_FOR:
                noticed.add(disk_key)
                why = "It goes on by itself then"
                said.append(
                    DiskLine(key, WAITS_FOR[detail].rstrip("."), why, False, kind="held_back")
                )
                continue
            if key in self._pressed:
                noticed.add(disk_key)
                continue
            if kind == "cannot_tell":
                said += self._cannot_tell(held)
                continue
            disk = disks.get(disk_key)
            # The Storage tab shows nothing of a disk that is no longer the library's.
            if disks and disk is None:
                continue
            noticed.add(disk_key)
            state = disk_state(kind, trusted=disk is None or disk.trusted, limit_reached=False)
            notice = _Notice(disk_key, state, need, title or "", key, next_bytes=next_bytes)
            said.append(self._disk_line(notice))
        for disk in disks.values():
            if disk.disk_key in noticed or not disk.trusted:
                continue
            if limit_stopped(self._conn, disk.disk_key, self._config, now_utc()):
                said.append(self._disk_line(_Notice(disk.disk_key, "limit", None, "", None)))
        return said

    def _disk_line(self, notice: _Notice) -> DiskLine:
        """The line of the disk in the state *notice* carries as its kind."""
        key, title = notice.key, notice.title
        told = (key,) if key and title else ()
        if notice.kind == MAKING_ROOM:
            line = f"Making room for {title}" if title else "Making room on a disk"
            why = "Removing titles as an admin asked" if key in self._pressed else ""
            why = why or "Evicting titles to free space"
            return DiskLine(key, line, why, False, kind=MAKING_ROOM, name=title, titles=told)
        if notice.kind == WAITING:
            line = f"{title} is waiting for space" if title else "A disk is short of space"
            why = "Undo a keep in Kept, or delete a title"
            return DiskLine(key, line, why, True, _KEPT, kind=WAITING, name=title, titles=told)
        if notice.kind == "limit":
            line = (
                f"{title} is held by today’s eviction limit"
                if title
                else "Today’s eviction limit is reached"
            )
            if self._coming(notice):
                why, needs, to = "It goes on by itself tomorrow", False, ""
            else:
                why, needs, to = "Allow more on the Storage tab", True, _STORAGE
            return DiskLine(key, line, why, needs, to, kind="limit", name=title, titles=told)
        why = (
            "Check the disk again on the Storage tab"
            if notice.kind == "stopped"
            else "Can’t trust a disk: see the Storage tab"
        )
        disk = disk_name(notice.disk, self._disks)
        line = f"Eviction has stopped on {disk}"
        return DiskLine(None, line, why, True, _STORAGE, kind="stopped", name=disk)

    def _cannot_tell(self, held: str | None) -> list[DiskLine]:
        """Downloads that cannot be told for one reason share a line. Each goes ahead all the
        same, and one that runs out of room says so itself."""
        alike: dict[tuple[str, bool], list[tuple[str, str | None]]] = {}
        for one in json.loads(held or "[]"):
            alike.setdefault((one["reason"], one["admin_fixes"]), []).append(
                (one["title"], one.get("key"))
            )
        said = []
        for (why, fixes), titles in alike.items():
            more = len(titles) - 1
            first = titles[0][0]
            what = f"{first} and {more} more fit" if more else f"{first} fits"
            said.append(
                DiskLine(
                    None,
                    f"mediaman can’t tell if {what}",
                    why,
                    fixes,
                    _LIBRARIES if fixes else "",
                    f"See all {len(titles)}" if more else "",
                    kind="cannot_tell",
                    titles=tuple(key for _, key in titles if key),
                )
            )
        return said

    def _to_do(self, notice: _Notice | None) -> str:
        """What an admin can do about a download held for room that none is coming for."""
        if notice is None:
            return "Free space on its disk, or try another copy."
        first = "Allow more today" if notice.kind == "limit" else "Free space there"
        return f"{self._hint(notice)} {first}, or try another copy."

    def _hint(self, notice: _Notice) -> str:
        """What an admin is told of the notice: how much room, and on which disk."""
        disk = disk_name(notice.disk, self._disks)
        need = format_bytes(notice.need).replace(".0 ", " ") if notice.need else ""
        if notice.detail in WAITS_FOR:
            return WAITS_FOR[notice.detail]
        if notice.kind == MAKING_ROOM:
            (gone,) = self._conn.execute(
                "SELECT COUNT(*) FROM audit_log"
                " WHERE action = 'evicted' AND detail = ? AND created_at >= ?",
                (notice.detail, notice.since or ""),
            ).fetchone()
            if gone:
                line = f"Evicted {gone} title{'s' if gone != 1 else ''} from {disk}"
                return f"{line}, {need} to go" if need else line
            line = f"Evicting older titles from {disk}"
            return f"{line}, {need}" if need else line
        needs = f"Needs {need or 'room'}"
        if notice.kind == "limit" and notice.next_bytes and not self._coming(notice):
            after = format_bytes(notice.next_bytes).replace(".0 ", " ")
            return (
                f"{needs} on {disk}. What would go there is {after},"
                " more than the daily eviction limit."
            )
        if notice.kind == "limit":
            return f"{needs} on {disk}. Today’s limit there is reached."
        if notice.reclaimable:
            there = format_bytes(notice.reclaimable).replace(".0 ", " ")
            return f"{needs} on {disk}; {there} there is reclaimable."
        return f"{needs} on {disk}. Nothing there is reclaimable."
