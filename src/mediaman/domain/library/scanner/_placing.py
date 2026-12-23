"""Where mediaman has the files Plex lists, for what a scan stores.

Plex may keep a library at another path than mediaman does. Its paths are mapped as they are
read, so that every stored path is mediaman's own. What is stored already is moved along when
mediaman's folder of a library changes, or is told for the first time: keeps and watches are found
by path. No path goes from a file that is on disk to one that is not.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from typing import Any, NamedTuple, cast

from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, plex_folders, plex_paths
from mediaman.domain.engine.library.plex_folders import Decisions
from mediaman.domain.library.metadata._plex_types import PlexMovieItem, PlexSeasonItem
from mediaman.domain.library.scanner.repository.media_items import HISTORY_UNREAD_KEY
from mediaman.shared.evicted import NOT_EVICTED
from mediaman.shared.time import now_iso

logger = logging.getLogger(__name__)

#: How many of a library's files are looked at to tell whether a folder is the right one.
_SAMPLE = 20

# Every column that holds the paths of library files, as one path or in JSON.
_PATH_COLUMNS = {
    "media_items": ("file_path", "tracked_files", "episode_keys"),
    "pruned_keeps": ("file_path", "tracked_files"),
    "pruned_show_seasons": ("file_path", "tracked_files"),
    "pruned_watches": ("file_path", "tracked_files"),
    "pruned_progress": ("file_path", "episode_path"),
    "scheduled_actions": ("removed_files",),
    "delete_intents": ("files",),
}


def placed_item[Item: (PlexMovieItem, PlexSeasonItem)](mapper: PathMapper, item: Item) -> Item:
    """*item*, as Plex lists it, with every path where mediaman has the file; one that cannot be
    placed stays Plex's own."""
    out: dict[str, Any] = dict(item)
    out["file_path"] = plex_paths.placed(mapper, out.get("file_path") or "")
    for files in ("tracked_files", "episodes"):
        if out.get(files):
            out[files] = [{**f, "path": plex_paths.placed(mapper, f["path"])} for f in out[files]]
    return cast(Item, out)


def _paths_in(value: object) -> Iterator[str]:
    """Each path in *value*, read from JSON, the keys that are paths too."""
    if isinstance(value, str):
        if value.startswith("/"):
            yield value
    elif isinstance(value, list):
        for one in value:
            yield from _paths_in(one)
    elif isinstance(value, dict):
        for key, one in value.items():
            yield from _paths_in(key)
            yield from _paths_in(one)


def _moved(value: object, moves: Mapping[str, str]) -> object:
    """*value*, read from JSON, with each path in it moved."""
    if isinstance(value, str):
        return moves.get(value, value)
    if isinstance(value, list):
        return [_moved(one, moves) for one in value]
    if isinstance(value, dict):
        return {_moved(key, moves): _moved(one, moves) for key, one in value.items()}
    return value


def _read(text: str) -> object:
    """What a column holds: JSON, or one path."""
    if not text.startswith(("[", "{")):
        return text
    try:
        return json.loads(text)
    except ValueError:
        return None


class _Text(NamedTuple):
    table: str
    column: str
    rowid: int
    text: str


def _stored(conn: sqlite3.Connection) -> Iterator[_Text]:
    """Every stored text that holds paths."""
    columns = [(t, c, "1") for t, all_of in _PATH_COLUMNS.items() for c in all_of]
    columns.append(("eviction_meta", "value", f"key = '{HISTORY_UNREAD_KEY}'"))
    for table, column, where in columns:
        # rationale: the names and the condition are the constants of this module, never a value.
        for row in conn.execute(  # nosec B608
            f"SELECT rowid, {column} FROM {table} WHERE {column} IS NOT NULL AND {where}"
        ):
            yield _Text(table, column, row[0], row[1])


def _moves(conn: sqlite3.Connection, before: Decisions, now: Decisions) -> dict[str, str]:
    """Where each stored path that is to move goes. Reads the disks where a file may still be at
    its stored path; raises ``on_disk.DiskSilent``."""
    if plex_folders.rules(before) == plex_folders.rules(now):
        return {}
    move = plex_paths.mover(before, now)
    moves = {
        path: there
        for path in {path for held in _stored(conn) for path in _paths_in(_read(held.text))}
        if (there := move(path)) != path
    }
    sources = [theirs for theirs, _ in plex_folders.rules(now)]
    sources += plex_folders.moved_folders(before, now)
    for source in sources:
        inside = [path for path in moves if plex_folders.under(os.path.normpath(path), [source])]
        if not inside:
            continue
        stay: dict[str, bool] = {}
        going = {path: moves[path] for path in inside}
        on_disk.look(source, partial(_note_those_that_stay, going, stay), stay.__len__)
        for path in inside:
            if stay.get(path):
                del moves[path]
    return moves


def _note_those_that_stay(going: Mapping[str, str], stay: dict[str, bool], folder: str) -> None:
    """Note of each path in *folder* whether its file is there and not where it is going."""
    if os.path.isdir(folder):
        for path, there in going.items():
            stay[path] = os.path.lexists(path) and not os.path.lexists(there)


def _sample(conn: sqlite3.Connection, library: str, folder: str) -> dict[str, int]:
    """Some files stored for *library* in *folder*, by their path in it, with their sizes."""
    found: dict[str, int] = {}
    for (text,) in conn.execute(
        "SELECT tracked_files FROM media_items WHERE CAST(plex_library_id AS TEXT) = ?"
        f" AND tracked_files IS NOT NULL AND unlisted = 0 AND {NOT_EVICTED} ORDER BY id",
        (library,),
    ):
        entries = _read(text)
        for file in entries if isinstance(entries, list) else ():
            path = os.path.normpath(str(file.get("path"))) if isinstance(file, dict) else ""
            if plex_folders.under(path, [folder]):
                size = file.get("size")
                found[os.path.relpath(path, folder)] = size if isinstance(size, int) else 0
            if len(found) == _SAMPLE:
                return found
    return found


def _how_many_in(folder: str, sample: Mapping[str, int]) -> int:
    """How many of the *sample* are in *folder*, each of its own size."""
    sizes = {os.path.join(folder, path): size for path, size in sample.items()}
    return len(sizes) - len(on_disk.unusable(folder, sizes))


def _evidence(conn: sqlite3.Connection) -> plex_folders.Evidence:
    def bears_out(library: str, theirs: str, mine: str) -> bool:
        sample = _sample(conn, library, theirs)
        return _how_many_in(mine, sample) * 2 >= len(sample)

    def went(library: str, old: str, new: str) -> bool | None:
        sample = _sample(conn, library, old)
        if _how_many_in(new, sample) * 2 >= len(sample):
            return True
        return False if _how_many_in(old, sample) else None

    return plex_folders.Evidence(bears_out, went)


class Settled(NamedTuple):
    #: Maps the paths Plex gives in this run; None where nothing is mapped.
    mapper: PathMapper | None
    #: Whether the way they are mapped changed.
    changed: bool


def settle(conn: sqlite3.Connection, begin: Callable[[sqlite3.Connection], None]) -> Settled:
    """Decide how Plex's paths are mapped, where a folder changed since the last scan, and move
    the stored ones along. *begin* takes the write lock, once the disks were read. No commit.

    While a disk does not answer, everything stays as it was decided last.
    """
    libraries, before = plex_paths.libraries(conn), plex_paths.decided(conn)
    now, moves = before, {}
    if {key: d.library for key, d in before.items()} != libraries or any(
        d.again for d in before.values()
    ):
        try:
            now = plex_folders.decide(
                libraries, before, plex_folders.Disk(strict=True), _evidence(conn)
            )
            moves = _moves(conn, before, now)
        except on_disk.DiskSilent as silent:
            logger.warning(
                "scanner.placing.disk_silent — folders are matched as before: %s", silent
            )
            now, moves = before, {}
    if now != before:
        begin(conn)
        _write(conn, moves)
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (plex_paths.DECIDED_KEY, json.dumps(plex_folders.written(now)), now_iso()),
        )
    rules = plex_folders.rules(now)
    return Settled(PathMapper(rules) if rules else None, rules != plex_folders.rules(before))


def _write(conn: sqlite3.Connection, moves: Mapping[str, str]) -> None:
    if not moves:
        return
    changed = []
    for held in _stored(conn):
        value = _read(held.text)
        moved = _moved(value, moves)
        if moved != value:
            changed.append((held, moved if isinstance(moved, str) else json.dumps(moved)))
    for held, text in changed:
        # rationale: the names are the constants of this module; every value is bound.
        conn.execute(  # nosec B608
            f"UPDATE {held.table} SET {held.column} = ? WHERE rowid = ?", (text, held.rowid)
        )
