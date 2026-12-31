"""Which downloads wait for room on their disk, as every page tells it.

A download waits for room, or has room made for it, where the evictor's notice says it is
making that room, or will once a new day's limit allows it, or, with no notice of it, where it
is held for want of room and eviction is on and makes room on its title's disk. It is then told
as importing: it carries on by itself. One held for want of room that none is coming for needs
attention, and is imported by itself once there is room. Either way a person may have another copy
fetched, a smaller one, or stop it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import NamedTuple

from mediaman.domain.downloads.format._types import DownloadItem
from mediaman.domain.engine.api import NO_ROOM, Engine, EngineError, TitleKey
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.disks import LibraryDisk, disk_name, known_disks, library_disks
from mediaman.domain.eviction.incoming import _by_path, notice_key, room_is_made_on
from mediaman.domain.eviction.line import GB
from mediaman.domain.eviction.removed import WAITS_FOR, shut_words
from mediaman.shared.arr_move import library_still_in_arr
from mediaman.shared.format import format_bytes

WAITING = "waiting"
MAKING_ROOM = "making_room"
_LABELS = {WAITING: "Waiting for space", MAKING_ROOM: "Making room"}


def label(making: bool) -> str:
    """What is said of a wait for room; *making* where titles are going for it now."""
    return _LABELS[MAKING_ROOM if making else WAITING]


def is_making(room: Mapping[str, object]) -> bool:
    """Whether titles are going now for what *room*, as ``Space.room`` tells it, is of."""
    return room.get("togo") is not None


# The notices of the evictor that are about a download.
_NOTICES = frozenset({"waiting", "limit", "making_room"})
# A download on its way that a notice of the evictor may name; one being fetched says that instead.
_ON_ITS_WAY = frozenset({"queued", "almost_ready"})

#: What is said of a download held for want of room that nothing makes room for.
NO_ROOM_WORDS = "There’s no room for it"
IMPORTS_ITSELF = "It’s added by itself once there is room"


class _Notice(NamedTuple):
    disk: str
    kind: str
    need: int | None
    title: str
    #: The kind and TMDB id it is for.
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
    """What holds eviction on a disk, as the Storage tab tells it: untrusted,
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
    def _disks(self) -> list[LibraryDisk]:
        return known_disks(self._conn) if self._stored else library_disks(self._conn)

    @cached_property
    def _config(self) -> EvictionConfig:
        return read_eviction_config(self._conn)

    @cached_property
    def _room_is_made(self) -> bool:
        return self._config.mode == "on" and not library_still_in_arr()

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

    def _notice_for(self, key: TitleKey | None) -> _Notice | None:
        """The notice of the title; of several, one that has no room coming."""
        ours = notice_key(key) if key else None
        found = [n for n in self._notices if n.key and n.key == ours]
        return min(found, key=self._coming, default=None)

    def limit_holds(self, key: TitleKey) -> bool:
        """Whether a disk's daily eviction limit holds back the room the title *key* waits for."""
        notice = self._notice_for(key)
        return notice is not None and notice.kind == "limit"

    def may_remove(self, key: TitleKey) -> bool:
        """Whether older titles may be removed to make room for a copy of the title *key*."""
        return self._room_is_made and any(
            disk.disk_key not in self._stopped and not disk.pooled for disk in self._disks_of(key)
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

    def room(self, key: TitleKey, ref: str, size: int = 0) -> dict[str, object]:
        """What the download or search *ref* of the title *key* needs of which disk, as far as
        the evictor's notice tells: the disk's name, the bytes it needs and, while room is made
        for it, those still to go; each None when not known. Where titles there stay as mediaman may
        not write to their folders, "shut" says so. *size* is that of a copy that is
        fetched only once there is room for it: with no notice of it, that tells what it needs."""
        notice = self._notice_for(key)
        disk = notice.disk if notice else None
        if disk is None and (folder := self._folders.get(ref)):
            found = _by_path(folder, self._disks)
            disk = found.disk_key if found else None
        need = notice.need if notice else None
        if notice is None and size and (there := self._disks_of(key)):
            # Imported where used: with downloads off no engine code is loaded.
            from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES

            found = max(there, key=lambda one: one.free_bytes)
            disk = found.disk_key
            keep = self._config.keep_free_gb * GB if self._config.mode == "on" else 0
            need = max(size + max(keep, MIN_FREE_AFTER_BYTES) - found.free_bytes, 0) or None
        making = notice is not None and notice.kind == MAKING_ROOM
        return {
            "disk": disk_name(disk, self._disks) if disk else None,
            "need": need,
            "togo": need if making else None,
            "shut": shut_words(notice.detail if notice else None),
        }

    def _disks_of(self, key: TitleKey) -> list[LibraryDisk]:
        """The disks the title's folders are on, those that can be read."""
        try:
            title = self._engine.title_for(key.kind, tmdb_id=key.tmdb_id)
        except EngineError:
            return []
        found = [_by_path(folder, self._disks) for folder in title.folders] if title else []
        return [disk for disk in found if disk is not None and disk.trusted]

    def waits(self, key: TitleKey, ref: str) -> bool:
        """Whether the download *ref*, held for want of room, waits for room that is on its way."""
        notice = self._notice_for(key)
        return self._makes_room_for(ref) if notice is None else self._coming(notice)

    def mark(self, item: DownloadItem, key: TitleKey | None, refs: Sequence[str]) -> None:
        """Tell *item*, the download or downloads *refs* of the title *key*, how it stands for
        room: ``space`` says which wait it is in, ``attention_hint`` how much on which disk
        and, where none is coming, what an admin can do, and ``held_for_room`` that another
        copy of it may be asked for."""
        held = item["state"] == "needs_attention" and item["attention"] == NO_ROOM
        if not held and item["state"] not in _ON_ITS_WAY:
            return
        notice = self._notice_for(key)
        if held:
            item["held_for_room"] = True
        if notice is not None and self._coming(notice):
            kind = MAKING_ROOM if notice.kind == MAKING_ROOM else WAITING
        elif notice is None and held and any(self._makes_room_for(ref) for ref in refs):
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
        return f"{needs} on {disk}. {shut_words(notice.detail) or 'Nothing there is reclaimable.'}"
