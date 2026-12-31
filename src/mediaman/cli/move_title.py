"""``mediaman-move-title``: move one named film or season to another disk.

``docker compose exec mediaman mediaman-move-title "<name or tmdb id>" --to "<disk>"`` queues the
move, which the running app carries out, and prints how it goes. It works with
``MEDIAMAN_AUTO_MOVE=off``.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path
from typing import NoReturn

from mediaman.config import ConfigError, load_config
from mediaman.domain.disks import moves
from mediaman.domain.engine.library import places
from mediaman.platform.db import init_db
from mediaman.platform.db.connection import SchemaTooOldError

_LOOK_EVERY = 3.0
_SAYS = {
    "plex_silent": "waiting for Plex to answer",
    "plex_empties_trash": "waiting for Plex’s automatic emptying of the trash to be switched off",
    "waiting_for_plex": "waiting for Plex to list the copy",
    "watching": "waiting until nobody is watching it",
    "disk_away": "waiting for a disk to come back",
    "title_busy": "waiting until nothing else is being done with it",
    "importing": "waiting until the import has ended",
    "no_room": "waiting for room on the disk",
    "no_leave": "mediaman may not delete from a folder of it",
    "delete_failed": "the original could not be deleted; it is tried again",
    "copy_failed": "the copy failed; it is tried again",
    "unlisted": "Plex did not list the copy",
    "other_item": "Plex shows the copy as another title and the two could not be joined",
    "unread": "a file of it cannot be read",
    "permission": "mediaman may not write on the disk",
    "target_exists": "another file is where the copy was to go",
    "file_changed": "a file of it changed",
    "not_a_file": "it is a link, not a file",
    "disk_gone": "a disk is gone",
    "nothing_there": "nothing of it is on that disk any more",
}


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _find(conn: sqlite3.Connection, wanted: str) -> list[sqlite3.Row]:
    """The films and shows called *wanted*, or with that TMDB id; else those with it in the name."""
    rows = conn.execute(
        "SELECT 'movie' AS kind, id, title, year, tmdb_id FROM engine_movies"
        " UNION ALL SELECT 'tv', id, title, year, tmdb_id FROM engine_series"
    ).fetchall()
    name = wanted.casefold()
    exact = [r for r in rows if r["title"].casefold() == name or str(r["tmdb_id"]) == wanted]
    return exact or [r for r in rows if name in r["title"].casefold()]


def _disk(conn: sqlite3.Connection, wanted: str) -> places.Disk:
    disks = places.disks(conn, "in_use", "emptying")
    found = [d for d in disks if d.name.casefold() == wanted.casefold() or str(d.id) == wanted]
    if not found:
        _fail(f"no disk in use is called {wanted}. There are: {', '.join(d.name for d in disks)}")
    return found[0]


def _named(row: sqlite3.Row) -> str:
    year = f" ({row['year']})" if row["year"] else ""
    what = "film" if row["kind"] == "movie" else "show"
    return f"{row['title']}{year}, {what}, TMDB {row['tmdb_id']}"


def _queue(conn: sqlite3.Connection, title: moves.Title, to: places.Disk) -> list[tuple[int, str]]:
    """Queue a move from each disk that has something of the title; each move's id and disk."""
    queued, refused = [], []
    disks = [d for d in places.disks(conn, "in_use", "emptying") if d.id != to.id]
    # Every disk is asked before any move is queued, which would answer for them all.
    asked = [(disk, moves.why_not(conn, title, disk.id, to.id)) for disk in disks]
    for disk, why in asked:
        if why is None:
            if move := moves.queue(conn, title, disk.id, to.id, "asked"):
                queued.append((move, disk.name))
                continue
            why = moves.why_not(conn, title, disk.id, to.id)
        if why and not why.startswith("nothing of it"):
            refused.append((disk.name, why))
    if not queued:
        _fail(refused[0][1] if refused else f"nothing of it is anywhere but on {to.name}")
    for from_name, why in refused:
        print(f"Not moving from {from_name}: {why}.")
    return queued


def _follow(conn: sqlite3.Connection, move_id: int) -> bool:
    """Print how the move goes until it ends; whether it was done."""
    said = ""
    while True:
        row = conn.execute("SELECT * FROM engine_moves WHERE id = ?", (move_id,)).fetchone()
        if row is None:
            print("The move is no longer on record.")
            return False
        state, why = row["state"], _SAYS.get(row["error"] or "", row["error"] or "")
        if state == "done":
            print("Done.")
            return True
        if state in ("failed", "cancelled"):
            print(f"Not moved: {why or state}.")
            return False
        if why:
            now = f"{why[0].upper()}{why[1:]}."
        elif state == "queued":
            now = "Queued. The running mediaman starts it within a minute."
        elif state == "copying" and row["bytes_total"]:
            now = f"Copying: {100 * row['bytes_done'] // row['bytes_total']}%."
        else:
            now = "Checking the copy." if state == "copied" else "Deleting the original."
        if now != said:
            print(now, flush=True)
            said = now
        time.sleep(_LOOK_EVERY)


def move_title_cli() -> None:
    """CLI entry point. Exits 1 where the move cannot be queued or does not end done."""
    parser = argparse.ArgumentParser(description="Move one film or season to another disk.")
    parser.add_argument("title", help="the film's or show's name, or its TMDB id")
    parser.add_argument("--season", type=int, help="one season of a show; all of them without it")
    parser.add_argument("--to", required=True, help="the disk's name or id")
    args = parser.parse_args()

    try:
        config = load_config()
    except ConfigError as exc:
        _fail(f"configuration is invalid: {exc}")
    db_path = Path(config.data_dir) / "mediaman.db"
    if not db_path.exists():
        _fail(f"there is no database at {db_path}")
    try:
        conn = init_db(str(db_path))
    except SchemaTooOldError as exc:
        _fail(str(exc))

    found = _find(conn, args.title)
    if not found:
        _fail(f"nothing is called {args.title}")
    if len(found) > 1:
        print("More than one title fits; name one by its TMDB id:", file=sys.stderr)
        for row in found:
            print(f"  {_named(row)}", file=sys.stderr)
        sys.exit(1)
    row = found[0]
    if args.season is not None and row["kind"] == "movie":
        _fail("a film has no seasons")
    to = _disk(conn, args.to)
    queued = _queue(conn, (row["kind"], row["id"], args.season), to)
    try:
        done = []
        for move_id, from_name in queued:
            print(f"Moving {row['title']} from {from_name} to {to.name}.")
            done.append(_follow(conn, move_id))
    except KeyboardInterrupt:
        print("\nThe move goes on without this.")
        return
    if not all(done):
        sys.exit(1)
