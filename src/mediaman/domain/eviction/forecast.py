"""What a download would have evicted were it wanted, by the evictor's own reckoning, for a person to
be told before they say that it is."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
from typing import Any, NoReturn, cast

from mediaman.domain.engine import current
from mediaman.domain.engine.api import DiskUse, Engine, Landing, RoomLeft
from mediaman.domain.eviction import run as evictor
from mediaman.domain.eviction.config import read_eviction_config
from mediaman.domain.eviction.disks import library_disks
from mediaman.domain.eviction.incoming import _by_path
from mediaman.domain.eviction.orders import kept_for_others


class _Wanted:
    """The download engine as it will be once *item*, which has yet to do *use*, is wanted."""

    def __init__(self, engine: Engine, item: Landing, use: DiskUse) -> None:
        self._engine, self._item, self._use = engine, item, use

    def landing_by_disk(self) -> Mapping[str, tuple[Landing, ...]]:
        by_root, root = dict(self._engine.landing_by_disk()), self._use.folder
        return by_root | {root: (*by_root.get(root, ()), self._item)}

    def still_to_write(self) -> Mapping[str, tuple[DiskUse, ...] | None]:
        return {**self._engine.still_to_write(), self._item.ref: (self._use,)}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._engine, name)


def _unread() -> NoReturn:
    raise LookupError("a forecast asks nothing of Plex")


def room_left(conn: sqlite3.Connection, item: Landing, use: DiskUse, now: datetime) -> RoomLeft:
    """The room there is for *item*, all of which is downloaded and has *use* yet to do to the disk
    of its library. It reads the disks: never on a page's own thread."""
    disks = library_disks(conn)
    disk = _by_path(item.folder, disks)
    if disk is None or not disk.trusted:
        return "unknown"
    cfg, engine = read_eviction_config(conn), current.engine()
    looks = []
    for each in (engine, cast("Engine", _Wanted(engine, item, use))):
        run = evictor._Pass(conn, each, disks, cfg, now, _unread, _unread, looks_only=True)
        look = run.look(disk)
        if look is None:
            return "unknown"
        looks.append(look)

    def short(look: evictor._Look) -> int:
        return look.short(run.keep_free, look.incoming.landings)

    if use.at_once > looks[1].free - kept_for_others(conn, item.folder, item.ref):
        return "short"
    before, after = (short(evictor._take_back(run, look, short, looks_only=True)) for look in looks)
    return "tight" if after > before else "enough"
