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
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from xml.etree.ElementTree import ParseError

import requests
from plexapi.exceptions import PlexApiException

from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, plex_folders, plex_paths
from mediaman.domain.engine.library.plex_folders import Decisions
from mediaman.domain.library.metadata._plex_types import PlexMovieItem, PlexSeasonItem
from mediaman.domain.library.scanner.repository.media_items import HISTORY_UNREAD_KEY
from mediaman.platform.http import SafeHTTPError
from mediaman.shared.time import now_iso

if TYPE_CHECKING:
    from mediaman.domain.library.metadata.plex import PlexClient

logger = logging.getLogger(__name__)

#: How many files of a folder of Plex's are looked for.
_SAMPLE = 20
#: What asking Plex may raise.
_UNANSWERED = (
    PlexApiException,
    requests.RequestException,
    SafeHTTPError,
    ParseError,
    ValueError,
)

#: By folder of Plex's: files in it, by their path in it, with their sizes.
type _Sample = dict[str, dict[str, int]]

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
    rules = plex_folders.rules(now)
    if plex_folders.rules(before) == rules:
        return {}
    mapped = [mine for d in before.values() for _, mine in d.rules]
    gone_to = PathMapper(plex_folders.moved_folders(before, now).items())
    forth = PathMapper(rules)
    moves = {}
    for path in {path for held in _stored(conn) for path in _paths_in(_read(held.text))}:
        # One mapped already may read as a path of Plex's in another library.
        done = plex_folders.under(os.path.normpath(path), mapped)
        there = plex_paths.placed(gone_to if done else forth, path)
        if there != path:
            moves[path] = there
    looked = on_disk.look_at_all(
        [*(theirs for theirs, _ in rules), *mapped], lambda folder: _left_in(folder, moves)
    )
    if silent := {*(theirs for theirs, _ in rules), *mapped} - looked.keys():
        raise on_disk.DiskSilent(min(silent))
    stay = {path for left in looked.values() for path in left or ()}
    return {path: there for path, there in moves.items() if path not in stay}


def _left_in(folder: str, moves: Mapping[str, str]) -> set[str]:
    """Which of the paths in *folder* have their file there, and none where they are to go."""
    if not os.path.isdir(folder):
        return set()
    return {
        path
        for path, there in moves.items()
        if plex_folders.under(os.path.normpath(path), [folder])
        and os.path.lexists(path)
        and not os.path.lexists(there)
    }


def _listed(plex: PlexClient, key: str, shows: bool, folders: Iterable[str]) -> _Sample:
    """Some files Plex lists in each of its *folders* of the library, by their path in it, with
    their sizes. Raises what Plex does."""
    sample: _Sample = {folder: {} for folder in folders}
    for file in plex.some_files(key, shows=shows):
        path = os.path.normpath(file["path"])
        folder = max((f for f in sample if plex_folders.under(path, [f])), key=len, default=None)
        if folder is not None and file["size"] and len(sample[folder]) < _SAMPLE:
            sample[folder][os.path.relpath(path, folder)] = file["size"]
            if all(len(files) == _SAMPLE for files in sample.values()):
                break
    return {folder: files for folder, files in sample.items() if files}


def _look(
    plex: PlexClient, types: Mapping[str, str], asked: Decisions
) -> dict[str, plex_folders.Found]:
    """Where the files Plex lists in each of the libraries *asked* of are, all disks looked at
    together. A library Plex or a disk does not answer for is left out."""
    samples: dict[str, _Sample] = {}
    for key, was in asked.items():
        if types.get(key) not in ("movie", "show"):
            continue
        try:
            samples[key] = _listed(plex, key, types[key] == "show", was.library.plex)
        except _UNANSWERED as exc:
            logger.warning("scanner.placing.no_answer library=%s: %s", key, type(exc).__name__)
    mine = {
        key: {f for f in (asked[key].library.root, *(m for _, m in asked[key].rules)) if f}
        for key in samples
    }
    wanted: dict[str, set[str]] = {}
    for key, sample in samples.items():
        for theirs, files in sample.items():
            for folder in (theirs, *mine[key]):
                wanted.setdefault(folder, set()).update(os.path.join(folder, p) for p in files)
    there = on_disk.look_at_all(wanted, lambda folder: on_disk.sizes_of(wanted[folder]))
    found = {}
    for key, sample in samples.items():
        if not all(folder in there for folder in (*sample, *(mine[key] if sample else ()))):
            logger.warning("scanner.placing.disk_silent library=%s", key)
            continue

        def share(folder: str, files: Mapping[str, int]) -> float:
            sizes = there[folder] or {}
            held = [size == sizes.get(os.path.join(folder, p)) for p, size in files.items()]
            return sum(held) / len(held)

        found[key] = plex_folders.Found(
            any(share(theirs, files) > 0 for theirs, files in sample.items()),
            {
                theirs: {folder for folder in mine[key] if share(folder, files) >= 0.5}
                for theirs, files in sample.items()
            },
        )
    return found


class Settled(NamedTuple):
    #: Maps the paths Plex gives in this run; None where nothing is mapped.
    mapper: PathMapper | None
    #: Whether the way they are mapped changed.
    changed: bool


def settle(
    conn: sqlite3.Connection,
    begin: Callable[[sqlite3.Connection], None],
    plex: PlexClient,
    types: Mapping[str, str],
) -> Settled:
    """Find out how Plex's paths are mapped, for each library where that is not known, and move
    the stored ones along. *types* are those of the libraries to ask *plex* of. *begin* takes the
    write lock, once the disks were read. No commit.
    """

    before = plex_paths.decided(conn)
    now = plex_folders.decide(
        plex_paths.libraries(conn), before, lambda asked: _look(plex, types, asked)
    )
    if now == before:
        rules = plex_folders.rules(now)
        return Settled(PathMapper(rules) if rules else None, False)
    try:
        moves = _moves(conn, before, now)
    except on_disk.DiskSilent as silent:
        logger.warning("scanner.placing.disk_silent — folders are matched as before: %s", silent)
        rules = plex_folders.rules(before)
        return Settled(PathMapper(rules) if rules else None, False)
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
