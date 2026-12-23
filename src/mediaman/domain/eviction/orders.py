"""What an admin pressed to have removed to make room for a title: the order of one disk.

``press`` works out what may be shown, and carries an order out in the evictor's own pass; here it
is kept, and read by whoever tells how it stands. One order a disk, in ``eviction_meta``. A
download that needs room on two disks has an order on each, of one ``plan``: they stand and end
together, each step of theirs kept at once, so that no restart parts them.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from typing import NamedTuple

from mediaman.domain.eviction.disks import known_disks
from mediaman.domain.eviction.incoming import _by_path
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_eviction_ids
from mediaman.shared.time import now_utc, parse_iso_utc

_KEY = "ordered:"
#: How long after the press, or after the last title that went, titles may go for it: what was
#: agreed to then is not agreed to for ever.
LASTS = timedelta(hours=1)
#: How long it waits for a Plex, a disk or a download client that does not answer.
_WAITS = timedelta(minutes=10)
#: How long after the room is there the download may take to go on by itself.
_GOES_ON = timedelta(minutes=5)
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
    #: What must be free on the disk for its downloads to be written.
    room: int = 0
    #: The titles that went, by id, and the bytes they freed.
    gone: tuple[str, ...] = ()
    freed: int = 0
    #: The title being removed: found again in a later pass, that removal was cut off.
    going: str = ""
    #: The titles of this order, or of one before it on the disk, a removal of which took a part.
    rest: tuple[str, ...] = ()
    #: Since when what it needs to know has not answered, and which that is: plex, disk or client.
    held: datetime | None = None
    waits: str = ""
    #: When a title went last.
    moved: datetime | None = None
    #: When it ended, and why it fell short: plex, disk or client where nothing could be removed
    #: as that did not answer, late where nothing went in time, stayed where titles did not go, ""
    #: where the room was made.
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

    def is_over(self, now: datetime) -> bool:
        """Whether nothing more may go for it: too long after the press, or after a title went."""
        return abs(now - (self.moved or self.at)) >= LASTS

    def goes_on(self, now: datetime) -> bool:
        """Whether its room is there, and its download only has yet to notice."""
        return self.ended is not None and not self.said and abs(now - self.ended) < _GOES_ON


def _read(disk: str, value: str) -> Order | None:
    try:
        kept = json.loads(value)
        for name in ("at", "held", "moved", "ended"):
            kept[name] = parse_iso_utc(kept[name])
        for name in ("refs", "gone", "rest"):
            kept[name] = tuple(map(str, kept[name]))
        for name in ("start", "need", "room", "freed"):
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


def write_orders(conn: sqlite3.Connection, orders: Iterable[Order]) -> None:
    """Keep each of *orders*, in place of any other of its disk. It does not commit."""
    conn.executemany(
        "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
        [
            (_KEY + order.disk, json.dumps(asdict(order), default=datetime.isoformat))
            for order in orders
        ],
    )


def save_orders(conn: sqlite3.Connection, orders: Iterable[Order]) -> None:
    """Keep each of *orders*, all at once. Commits."""
    with conn:
        write_orders(conn, orders)


def forget_orders(conn: sqlite3.Connection, orders: Iterable[Order]) -> None:
    """Drop *orders*, with nothing more to tell of them. Commits."""
    with conn:
        conn.executemany(
            "DELETE FROM eviction_meta WHERE key = ?", [(_KEY + order.disk,) for order in orders]
        )


def end_orders(
    conn: sqlite3.Connection, orders: Sequence[Order], now: datetime, said: str = ""
) -> None:
    """End *orders*, all those of one press, so that nothing more goes for them, and keep what
    became of them. Commits."""
    if said and any(order.gone for order in orders):
        said = "stayed"  # the other words say that nothing went
    save_orders(
        conn, [replace(order, ended=now, held=None, waits="", said=said) for order in orders]
    )


def by_press(orders: Iterable[Order]) -> list[list[Order]]:
    """*orders*, those of one press together."""
    found: dict[tuple[str, str], list[Order]] = {}
    for order in orders:
        found.setdefault((order.key, order.plan), []).append(order)
    return list(found.values())


def unfinished(conn: sqlite3.Connection) -> set[str]:
    """The titles of an order, over or not, that part of went and the rest is still to go."""
    rest = {one for order in read_orders(conn) for one in order.rest}
    if not rest:
        return rest
    lined_up = fetch_eviction_ids(conn)
    marks = ",".join("?" * len(lined_up))
    # rationale: only "?" placeholders are interpolated; every value is bound
    rows = conn.execute(
        f"SELECT media_item_id FROM scheduled_actions WHERE id IN ({marks})",  # nosec B608
        lined_up,
    )
    return rest.intersection(row[0] for row in rows)


class Reserve(NamedTuple):
    """Room on a disk that is kept for the downloads it was made for."""

    disk: str
    #: What must be free there for them to be written.
    bytes: int
    #: The downloads, held until then.
    refs: tuple[str, ...]
    #: The title a release of which is still to be fetched, as a notice keys it, or "".
    key: str


def reserves(conn: sqlite3.Connection, now: datetime | None = None) -> list[Reserve]:
    """The room kept for what titles were or are being removed for. It is taken for everybody else
    who asks whether there is room, and is no need of its own: no title goes for it. It is kept
    until its downloads go on, and for a while alone, by when the press was and when the room was
    there, whoever is there to end it."""
    now = now or now_utc()
    found = []
    for order in read_orders(conn):
        takes = order.is_open and not order.is_over(now)
        if not (takes or order.goes_on(now)):
            continue
        marks = ",".join("?" * len(order.refs))
        # rationale: only "?" placeholders are interpolated; every value is bound
        states = conn.execute(
            f"SELECT state FROM engine_grabs WHERE tracking_id IN ({marks})",  # nosec B608
            order.refs,
        ).fetchall()
        if states:
            if any(state == "held" for (state,) in states):
                found.append(Reserve(order.disk, order.room, order.refs, ""))
        elif not _is_fetched(conn, order):
            found.append(Reserve(order.disk, order.room, order.refs, order.key))
    return found


def _is_fetched(conn: sqlite3.Connection, order: Order) -> bool:
    """Whether a download of the order's title was sent since the press."""
    kind, _, tmdb_id = order.key.partition(":")
    row = conn.execute(
        "SELECT 1 FROM engine_grabs g"
        " LEFT JOIN engine_movies m ON g.kind = 'movie' AND m.id = g.title_id"
        " LEFT JOIN engine_series t ON g.kind = 'tv' AND t.id = g.title_id"
        " WHERE g.kind = ? AND COALESCE(m.tmdb_id, t.tmdb_id) = ? AND g.created_at >= ? LIMIT 1",
        (kind, int(tmdb_id), order.at.isoformat()),
    ).fetchone()
    return row is not None


def is_on(conn: sqlite3.Connection, reserve: Reserve, folder: str) -> bool:
    """Whether *reserve* is on the disk of the engine's *folder*, of a title or a finished
    download. One that cannot be told may be."""
    disk = _by_path(folder, known_disks(conn))
    return disk is None or disk.disk_key == reserve.disk


def kept_for_others(conn: sqlite3.Connection, folder: str, ref: str) -> int:
    """The bytes on the disk of *folder* that are kept for other downloads than *ref*."""
    return sum(
        one.bytes for one in reserves(conn) if ref not in one.refs and is_on(conn, one, folder)
    )


def hold(conn: sqlite3.Connection, orders: Iterable[Order], why: str, now: datetime) -> None:
    """Let *orders* wait for what does not answer, *why* being plex, disk or client, and end those
    that have waited long enough. Commits."""
    for each in by_press(orders):
        since = min((order.held for order in each if order.held), default=now)
        if abs(now - since) >= _WAITS:
            end_orders(conn, each, now, why)
        else:
            save_orders(conn, [replace(order, held=since, waits=why) for order in each])


def open_orders(conn: sqlite3.Connection, now: datetime) -> list[Order]:
    """The orders to carry out; ends one pressed too long ago, and forgets what is old."""
    found = []
    kept = read_orders(conn)
    rest = unfinished(conn) if any(order.rest for order in kept) else set()
    for each in by_press(kept):
        going = [order for order in each if order.is_open]
        old = [
            order
            for order in each
            if order.ended and abs(now - order.ended) >= _TOLD and rest.isdisjoint(order.rest)
        ]
        if old:
            forget_orders(conn, old)
        if going and all(order.is_over(now) for order in going):
            end_orders(conn, going, now, "late")
        else:
            found += going
    return found
