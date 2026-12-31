"""The disks the library folders are on, and where each file lies.

The one place that joins them. A file's path is its root folder, its folder and its relative
path, the first two being its own or else its title's (the ``engine_file_places`` view). Only
``ensure_disks`` writes.
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import sqlite3
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import NamedTuple

from mediaman.platform.db import write_transaction
from mediaman.platform.storage import mounts
from mediaman.platform.storage.disk_reads import patiently
from mediaman.shared.settings_reader import get_setting
from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

#: A disk's NZBGet step waits this long for NZBGet to be idle before downloads go on.
NZBGET_WAIT = timedelta(hours=6)
# Parts of a path that tell no disk from another.
_PLAIN_PARTS = frozenset({"media", "data", "library", "disks", "mnt", "volumes"})


class Root(NamedTuple):
    id: int
    path: str
    kind: str
    library: str | None
    category: str | None
    plex_path: str | None
    disk_id: int | None


class Disk(NamedTuple):
    id: int
    name: str
    path: str
    shared: bool
    state: str
    speed: int | None
    bad: bool
    plex_sees: bool | None
    roots: tuple[Root, ...]


def short_name(path: str, others: Collection[str]) -> str:
    """What to call the disk at *path*: the last part of it that none of the *others* has."""
    every = [part for part in path.split("/") if part]
    parts = [p for p in every if p.casefold() not in _PLAIN_PARTS] or every
    if not parts:
        return path
    theirs = {p.casefold() for other in others if other != path for p in other.split("/")}
    return next((p for p in reversed(parts) if p.casefold() not in theirs), parts[-1])


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _above(roots: list[str]) -> str:
    """The folder above *roots* where that is on the same mount, else the first of them."""
    common = posixpath.commonpath([posixpath.dirname(root) for root in roots])
    try:
        if common != "/" and all(mounts.same_mount(root, common) for root in roots):
            return common
    except OSError:
        pass
    return roots[0]


def ensure_disks(conn: sqlite3.Connection) -> None:
    """Give each root folder that has no disk the disk it is on, made where there is none yet.
    A row already there for that disk is taken, whether or not any folder still points at it,
    and one that counted as gone is in use again.

    A folder whose disk does not answer, or is away, is left for a later call. Reads disks, so
    not to be called inside a write transaction.
    """
    rows = conn.execute("SELECT id, path, disk_id FROM engine_root_folders ORDER BY id").fetchall()
    if all(row["disk_id"] is not None for row in rows):
        return
    # Imported where used: both import this module's neighbours.
    from mediaman.domain.engine.library import presence
    from mediaman.domain.eviction import disks as reading

    known = conn.execute("SELECT id, path, state FROM engine_disks ORDER BY id").fetchall()
    with patiently():
        found = reading._reads.read_all(
            dict.fromkeys([row["path"] for row in (*rows, *known)]), reading._read
        )
    read = {path: at for path, at in found.items() if isinstance(at, reading._Reading)}
    there = {
        row["path"]: read[row["path"]]
        for row in rows
        if row["path"] in read and not presence.is_away(conn, row["path"], read[row["path"]].look)
    }
    table = reading._mount_table()

    def same(root: str, other: str) -> bool:
        return other in read and reading._one_disk(there[root], read[other], table)

    def row_of(path: str) -> int | None:
        """The disk there already that the folder at *path* is on."""
        holding = [
            d
            for d in known
            if (path == d["path"] or (_under(path, d["path"]) and same(path, d["path"])))
            and not presence.is_replaced(conn, d["id"])
        ]
        if holding:
            return int(max(holding, key=lambda d: len(d["path"]))["id"])
        # One that is gone is taken back by its path alone: its path may now read another disk.
        kept = {d["id"]: d["path"] for d in known if d["state"] != "gone"}
        beside = (
            r["disk_id"]
            for r in rows
            if r["disk_id"] in kept and r["path"] in there and same(path, r["path"])
        )
        return next(beside, next((i for i, at in kept.items() if same(path, at)), None))

    joining: dict[int, list[str]] = {}
    new: list[list[str]] = []
    for row in rows:
        path = row["path"]
        if row["disk_id"] is not None or path not in there:
            continue
        disk_id = row_of(path)
        if disk_id is not None:
            joining.setdefault(disk_id, []).append(path)
            continue
        group = next((g for g in new if same(path, g[0])), None)
        if group is None:
            new.append([path])
        else:
            group.append(path)

    ids = {row["path"]: row["id"] for row in rows}
    old = {d["id"]: d["path"] for d in known}
    used = set(old.values())
    for disk_id, added in joining.items():
        theirs = [r["path"] for r in rows if r["disk_id"] == disk_id and r["path"] in there]
        try:
            _join(conn, disk_id, old[disk_id], [ids[p] for p in added], theirs, added, used)
        except sqlite3.Error:
            logger.exception("the disk of %s could not be written down", added[0])
    for group in new:
        path = _above(group)
        path = group[0] if path in used else path
        try:
            _make(conn, path, [ids[p] for p in group], used)
        except sqlite3.Error:
            logger.exception("the disk of %s could not be written down", group[0])
        used.add(path)
    presence.fill_marks(
        conn,
        {
            path: at.look
            for path, at in there.items()
            if at.look.marked and not at.look.mark and at.look.holds
        },
    )


def _join(
    conn: sqlite3.Connection,
    disk_id: int,
    at: str,
    root_ids: list[int],
    theirs: list[str],
    added: list[str],
    used: set[str],
) -> None:
    """Put the folders *added* on the disk at *at*, widening its path to hold them where it can."""
    wider = at
    if not all(_under(path, at) for path in added):
        above = _above(theirs + added)
        if above not in used and _under(at, above) and all(_under(p, above) for p in added):
            wider = above
    with write_transaction(conn):
        _place(conn, disk_id, root_ids)
        conn.execute("UPDATE engine_disks SET path = ? WHERE id = ?", (wider, disk_id))
        conn.execute(
            "UPDATE engine_disks SET state = 'in_use', gone_at = NULL, gone_said = NULL,"
            " away_since = NULL, away_seconds = 0, asked_at = NULL, answer = NULL"
            " WHERE id = ? AND state = 'gone'",
            (disk_id,),
        )
    used.add(wider)


def _make(conn: sqlite3.Connection, path: str, root_ids: list[int], used: set[str]) -> None:
    """A row for the disk at *path*, with the folders of *root_ids* that still have none."""
    with write_transaction(conn):
        unplaced = [
            root_id
            for root_id in root_ids
            if conn.execute(
                "SELECT 1 FROM engine_root_folders WHERE id = ? AND disk_id IS NULL", (root_id,)
            ).fetchone()
        ]
        if not unplaced:
            return
        names = {row["name"] for row in conn.execute("SELECT name FROM engine_disks")}
        base = name = short_name(path, used)
        number = 1
        while name in names:
            number += 1
            name = f"{base} {number}"
        made = conn.execute(
            "INSERT INTO engine_disks (name, path, added_at) VALUES (?, ?, ?)",
            (name, path, now_iso()),
        )
        _place(conn, made.lastrowid, unplaced)


def _place(conn: sqlite3.Connection, disk_id: int | None, root_ids: list[int]) -> None:
    conn.executemany(
        "UPDATE engine_root_folders SET disk_id = ? WHERE id = ? AND disk_id IS NULL",
        [(disk_id, root_id) for root_id in root_ids],
    )


def _root(row: sqlite3.Row) -> Root:
    return Root(
        row["id"],
        row["path"],
        row["kind"],
        row["plex_library_id"],
        row["category"],
        row["plex_path"],
        row["disk_id"],
    )


def _disk(conn: sqlite3.Connection, row: sqlite3.Row) -> Disk:
    roots = conn.execute(
        "SELECT * FROM engine_root_folders WHERE disk_id = ? ORDER BY id", (row["id"],)
    )
    return Disk(
        row["id"],
        row["name"],
        row["path"],
        bool(row["shared"]),
        row["state"],
        row["speed"],
        row["bad_since"] is not None,
        None if row["plex_sees"] is None else bool(row["plex_sees"]),
        tuple(_root(root) for root in roots),
    )


def disks(conn: sqlite3.Connection, *states: str) -> list[Disk]:
    """The disks in one of *states*: by default those in use, being emptied or empty."""
    states = states or ("in_use", "emptying", "empty")
    marks = ", ".join("?" * len(states))
    rows = conn.execute(
        f"SELECT * FROM engine_disks WHERE state IN ({marks}) ORDER BY id",  # nosec B608
        states,
    ).fetchall()
    return [_disk(conn, row) for row in rows]


def disk(conn: sqlite3.Connection, disk_id: int) -> Disk | None:
    """The disk, whatever its state."""
    row = conn.execute("SELECT * FROM engine_disks WHERE id = ?", (disk_id,)).fetchone()
    return None if row is None else _disk(conn, row)


def folders(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Every folder each library may have titles in, by library id: the one set for it in
    Settings, its root folder and its folders on shared disks; none on a disk that is gone."""
    found: dict[str, dict[str, None]] = {}

    def add(library: object, path: str) -> None:
        found.setdefault(str(library), {})[os.path.normpath(path)] = None

    typed = get_setting(conn, "disk_thresholds", default={})
    for library, cfg in typed.items() if isinstance(typed, dict) else ():
        path = cfg.get("path") if isinstance(cfg, dict) else None
        if isinstance(path, str) and path.strip():
            add(library, path.strip())
    for row in conn.execute(
        "SELECT l.plex_library_id AS library, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id"
        " UNION ALL SELECT r.plex_library_id, r.path FROM engine_root_folders r"
        " JOIN engine_disks d ON d.id = r.disk_id"
        " WHERE d.shared = 1 AND r.plex_library_id IS NOT NULL"
    ):
        add(row["library"], row["path"])
    states = {r["path"]: r["state"] for r in conn.execute("SELECT path, state FROM engine_disks")}

    def gone(path: str) -> bool:
        above = max((d for d in states if _under(path, d)), key=len, default=None)
        return above is not None and states[above] == "gone"

    return {lib: kept for lib, own in found.items() if (kept := [p for p in own if not gone(p)])}


def _ready(row: sqlite3.Row) -> bool:
    if row["state"] != "in_use" or row["bad_since"] is not None:
        return False
    steps = json.loads(row["setup"] or "{}")
    # A disk in use goes on serving while more is set up on it: only the new folders wait.
    return all(step.get("state") == "done" for step in steps.values()) or row["id"] not in (
        steps.get("folders", {}).get("roots", ())
    )


def roots_for(conn: sqlite3.Connection, library: str, kind: str) -> list[Root]:
    """The root folders of *kind* a new title of *library* may go to: on disks in use, set up
    and not failing. The library's own root folder counts while it has no disk yet."""
    rows = conn.execute(
        "SELECT r.*, d.state, d.setup, d.bad_since, d.shared,"
        " r.id IS (SELECT root_folder_id FROM engine_library_settings"
        "  WHERE plex_library_id = :library) AS own"
        " FROM engine_root_folders r LEFT JOIN engine_disks d ON d.id = r.disk_id"
        " WHERE r.kind = :kind ORDER BY r.id",
        {"library": library, "kind": kind},
    ).fetchall()
    return [
        _root(row)
        for row in rows
        if (row["own"] or (row["plex_library_id"] == library and row["shared"]))
        and (row["disk_id"] is None or _ready(row))
    ]


def file_path(conn: sqlite3.Connection, kind: str, file_id: int) -> str | None:
    """Where the file (``movie`` or ``episode``) is; None where that is not recorded."""
    row = conn.execute(
        "SELECT path FROM engine_file_places WHERE kind = ? AND file_id = ?", (kind, file_id)
    ).fetchone()
    return None if row is None else row["path"]


def root_of_file(conn: sqlite3.Connection, kind: str, file_id: int) -> Root | None:
    row = conn.execute(
        "SELECT r.* FROM engine_file_places p JOIN engine_root_folders r"
        " ON r.id = p.root_folder_id WHERE p.kind = ? AND p.file_id = ?",
        (kind, file_id),
    ).fetchone()
    return None if row is None else _root(row)


def root_of_grab(conn: sqlite3.Connection, grab_id: int) -> Root | None:
    row = conn.execute(
        "SELECT r.* FROM engine_grab_places p JOIN engine_root_folders r"
        " ON r.id = p.root_folder_id WHERE p.grab_id = ?",
        (grab_id,),
    ).fetchone()
    return None if row is None else _root(row)


def category_for(root: Root, kind: str, categories: Mapping[str, str]) -> str:
    """The download client's category for what goes to *root*: the folder's own, else the
    client's for the *kind*."""
    return root.category or categories[kind]


def is_shared(conn: sqlite3.Connection) -> bool:
    """Whether two or more disks hold titles and at least one of them serves every library."""
    held = disks(conn, "in_use", "emptying")
    return len(held) > 1 and any(d.shared for d in held)


def nzbget_waits(conn: sqlite3.Connection, now: datetime) -> bool:
    """Whether a disk's NZBGet step has waited for NZBGet to be idle for under six hours."""
    for row in conn.execute("SELECT setup FROM engine_disks WHERE state != 'gone'"):
        step = json.loads(row["setup"] or "{}").get("nzbget") or {}
        since = parse_iso_utc(step.get("since"))
        if step.get("state") in ("todo", "doing") and since and now - since < NZBGET_WAIT:
            return True
    return False
