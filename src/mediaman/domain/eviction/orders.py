"""What an admin pressed to have removed to make room for a title: the order of one disk.

``press`` works out what may be shown, and carries an order out in the evictor's own pass; here it
is kept, and read by whoever tells how it stands. One order a disk, in ``eviction_meta``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta

from mediaman.shared.time import parse_iso_utc

_KEY = "ordered:"
#: How long after the press titles may go for it: what was agreed to then is not agreed to for ever.
LASTS = timedelta(hours=1)
#: How long it waits for a Plex, a disk or a download client that does not answer.
_WAITS = timedelta(minutes=10)
#: How long after the room is there the download may take to go on by itself.
_GOES_ON = timedelta(minutes=3)
#: How long what became of it is told.
_TOLD = timedelta(days=1)


@dataclass(frozen=True)
class Ordered:
    """A title as it was shown: what it frees, and fingerprints of its files and of who played
    it, by which it is known to be as it was."""

    id: str
    name: str
    bytes: int
    files: str
    plays: str


@dataclass(frozen=True)
class Order:
    disk: str
    #: The title room is made for, as an eviction notice keys it, and its name.
    key: str
    title: str
    #: Its downloads and releases that wait for the room.
    refs: tuple[str, ...]
    #: The digest of all that was shown, and who pressed it when.
    plan: str
    by: str
    at: datetime
    titles: tuple[Ordered, ...]
    #: The bytes that were missing at the press, and that are now.
    start: int
    need: int
    #: The titles that went, by id, and the bytes they freed.
    gone: tuple[str, ...] = ()
    freed: int = 0
    #: The title being removed: found again in a later pass, that removal was cut off.
    going: str = ""
    #: Since when what it needs to know has not answered.
    held: datetime | None = None
    #: When it ended, and why it fell short: plex or disk where nothing could be removed as that
    #: did not answer, stayed where titles did not go, "" where the room was made.
    ended: datetime | None = None
    said: str = ""
    #: The titles that stayed, each with why.
    kept_back: tuple[tuple[str, str], ...] = ()

    @property
    def is_open(self) -> bool:
        return self.ended is None

    @property
    def left(self) -> list[Ordered]:
        """The titles that have not gone."""
        return [one for one in self.titles if one.id not in self.gone]

    def goes_on(self, now: datetime) -> bool:
        """Whether its room is there, and its download only has yet to notice."""
        return self.ended is not None and not self.said and abs(now - self.ended) < _GOES_ON


def _read(disk: str, value: str) -> Order | None:
    try:
        kept = json.loads(value)
        for name in ("at", "held", "ended"):
            kept[name] = parse_iso_utc(kept[name])
        for name in ("refs", "gone"):
            kept[name] = tuple(map(str, kept[name]))
        for name in ("start", "need", "freed"):
            kept[name] = int(kept[name])
        kept["titles"] = tuple(Ordered(**one) for one in kept["titles"])
        kept["kept_back"] = tuple((str(name), str(why)) for name, why in kept["kept_back"])
        return Order(**{**kept, "disk": disk}) if kept["at"] else None
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None


def read_orders(conn: sqlite3.Connection) -> list[Order]:
    """Every order kept, by its disk; one that cannot be read is none, and removes nothing."""
    rows = conn.execute(
        "SELECT key, value FROM eviction_meta WHERE substr(key, 1, ?) = ? ORDER BY key",
        (len(_KEY), _KEY),
    )
    found = [_read(key.removeprefix(_KEY), value) for key, value in rows.fetchall()]
    return [one for one in found if one is not None]


def save_order(conn: sqlite3.Connection, order: Order) -> None:
    """Keep *order*, in place of any other of its disk. It does not commit."""
    conn.execute(
        "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
        (_KEY + order.disk, json.dumps(asdict(order), default=datetime.isoformat)),
    )


def forget_order(conn: sqlite3.Connection, order: Order) -> None:
    """Drop *order*, with nothing more to tell of it. Commits."""
    with conn:
        conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_KEY + order.disk,))


def end_order(
    conn: sqlite3.Connection,
    order: Order,
    now: datetime,
    said: str = "",
    kept_back: Sequence[tuple[str, str]] = (),
) -> None:
    """End *order*, so that nothing more goes for it, and keep what became of it. Commits."""
    if said and order.gone:
        said = "stayed"  # the other words say that nothing went
    ended = replace(order, ended=now, held=None, said=said, kept_back=tuple(kept_back))
    with conn:
        save_order(conn, ended)


def hold(conn: sqlite3.Connection, orders: Iterable[Order], why: str, now: datetime) -> None:
    """Let *orders* wait for what does not answer, *why* being plex, disk or client, and end each
    that has waited long enough. Commits."""
    for order in orders:
        since = order.held or now
        if abs(now - since) >= _WAITS:
            end_order(conn, order, now, why if why in ("plex", "disk") else "stayed")
        elif order.held is None:
            with conn:
                save_order(conn, replace(order, held=now))


def open_orders(conn: sqlite3.Connection, now: datetime) -> list[Order]:
    """The orders to carry out; ends one pressed too long ago, and forgets what is old."""
    found = []
    for order in read_orders(conn):
        if order.ended is not None:
            if abs(now - order.ended) >= _TOLD:
                forget_order(conn, order)
        elif abs(now - order.at) >= LASTS:
            end_order(conn, order, now, "stayed")
        else:
            found.append(order)
    return found
