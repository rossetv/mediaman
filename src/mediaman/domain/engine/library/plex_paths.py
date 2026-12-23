"""Where what Plex lists is for mediaman: Plex may see a library folder at a path of its own.

Plex's folders of a library, as it last listed them, are mapped onto the root folder chosen for
it, unless both see its files at the same paths (``plex_folders`` decides). A title's path that no
such folder and no folder of mediaman's holds cannot be placed: it may be in the folder of its own
library, and a disk is protected as if it were.

What a scan stores is mapped already, by what it decided and keeps: a stored path is read with
``stored_mapper``, one Plex gives now with ``path_mapper``.
"""

from __future__ import annotations

import os
import posixpath
import sqlite3
from collections.abc import Callable

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import plex_folders
from mediaman.domain.engine.library.plex_folders import (
    Decisions,
    Disk,
    Library,
    plex_folder,
    posix,
)
from mediaman.domain.engine.library.plex_folders import under as _under
from mediaman.shared.evicted import NOT_EVICTED, has_titles
from mediaman.shared.settings_reader import get_setting

#: The setting that keeps each library's folders as Plex last listed them, by library id.
LOCATIONS_KEY = "setup_plex_locations"
#: The setting that keeps what the last scan decided of each library's folders.
DECIDED_KEY = "plex_folders_decided"
#: How long someone who waits gives a disk to say what a folder is.
_LIVE_SECONDS = 2.0

__all__ = [
    "DECIDED_KEY",
    "LOCATIONS_KEY",
    "ToPlex",
    "as_mediaman_sees",
    "decided",
    "is_worked_out",
    "libraries",
    "locations",
    "may_hold",
    "mover",
    "path_mapper",
    "placed",
    "plex_folder",
    "posix",
    "recorded",
    "stored_mapper",
]


def locations(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Each library's folders as Plex last listed them, by library id."""
    parsed = get_setting(conn, LOCATIONS_KEY, default={})
    if not isinstance(parsed, dict):
        return {}
    return {
        str(lib): [str(f) for f in folders if isinstance(f, str)]
        for lib, folders in parsed.items()
        if isinstance(folders, list)
    }


def libraries(conn: sqlite3.Connection) -> dict[str, Library]:
    """Each library Plex keeps folders of, or that has a root folder, as both know it now.

    The folders are the ones Plex lists for the library, never guessed from where its titles
    sit: a library whose titles all share a subfolder would otherwise map that subfolder onto
    the root. A Windows folder is not mapped, so its files are skipped with the reason.
    """
    listed = locations(conn)
    paths = dict(conn.execute("SELECT id, path FROM engine_root_folders"))
    roots = {
        lib["plex_library_id"]: os.path.normpath(root)
        for lib in config_store.list_library_settings(conn)
        if (root := paths.get(lib["root_folder_id"])) is not None
    }
    typed = _typed_folders(conn)
    return {
        lib: Library(tuple(posix(listed.get(lib, []))), roots.get(lib), typed.get(lib))
        for lib in sorted({*listed, *roots})
    }


def decided(conn: sqlite3.Connection) -> Decisions:
    """What the last scan decided, by library id."""
    kept = get_setting(conn, DECIDED_KEY, default={})
    return plex_folders.read(kept) if isinstance(kept, dict) else {}


def _now(conn: sqlite3.Connection) -> Decisions:
    """What the last scan decided, or, where a folder changed since, what the next one would."""
    libs, before = libraries(conn), decided(conn)
    if {lib: found.library for lib, found in before.items()} == libs:
        return before
    return plex_folders.decide(libs, before, Disk(seconds=_LIVE_SECONDS))


def path_mapper(conn: sqlite3.Connection) -> PathMapper:
    """A path as Plex names it now, to the same as mediaman does."""
    return PathMapper(plex_folders.rules(_now(conn)))


def is_worked_out(conn: sqlite3.Connection) -> Callable[[str], bool]:
    """Tells whether a stored path is one mediaman worked out, not Plex's own word."""
    folders = plex_folders.mapped_onto(decided(conn))
    return lambda path: _under(os.path.normpath(path), folders)


def placed(mapper: PathMapper, path: str) -> str:
    """*path*, as Plex names it, where mediaman has it; just as it is where the two are the same
    or it cannot be told."""
    if ".." in path.split("/"):  # refused where it is used, so never made to look plain
        return path
    there = as_mediaman_sees(mapper, path)
    return there if there and there != posixpath.normpath(path) else path


def stored_mapper(conn: sqlite3.Connection) -> Callable[[str], str]:
    """Maps a stored path to where mediaman has the file now."""
    return mover(decided(conn), _now(conn))


def mover(before: Decisions, now: Decisions) -> Callable[[str], str]:
    """Maps a path stored while *before* held to where mediaman has the file by *now*. One already
    mapped stays as it is unless mediaman's own folder of the library changed."""
    if before == now:
        return lambda path: path
    mine = plex_folders.mapped_onto(before)
    gone_to = plex_folders.moved_folders(before, now)
    forth = PathMapper(plex_folders.rules(now))

    def move(path: str) -> str:
        there = os.path.normpath(path)
        if ".." in path.split("/") or not _under(there, mine):
            return placed(forth, path)
        for old, new in gone_to.items():
            if _under(there, [old]):
                return new.rstrip("/") + there.removeprefix(old.rstrip("/"))
        return path

    return move


class ToPlex(PathMapper):
    """A path as mediaman names it, to the same as Plex does, by the folders as they are when
    asked."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        super().__init__(())
        self._connect = connect

    def map(self, remote_path: str) -> str:
        return PathMapper(plex_folders.back(_now(self._connect()))).map(remote_path)


def as_mediaman_sees(mapper: PathMapper, path: str) -> str:
    """*path*, as Plex names it, where mediaman does; empty where that cannot be told."""
    try:
        return posixpath.normpath(mapper.map(posixpath.normpath(path)))
    except ValueError:
        return ""


def _library_folders(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """The folders mediaman has each library in: its root folder, and the one set for its disk."""
    found: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT l.plex_library_id, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id"
    ):
        found.setdefault(str(row[0]), set()).add(os.path.normpath(row[1]))
    for lib, path in _typed_folders(conn).items():
        found.setdefault(lib, set()).add(path)
    return found


def _typed_folders(conn: sqlite3.Connection) -> dict[str, str]:
    """The folder each library has under Libraries & Paths."""
    thresholds = get_setting(conn, "disk_thresholds", default={})
    return {
        str(lib): os.path.normpath(path.strip())
        for lib, cfg in (thresholds.items() if isinstance(thresholds, dict) else ())
        if isinstance(path := cfg.get("path") if isinstance(cfg, dict) else None, str)
        and path.strip()
    }


def recorded(conn: sqlite3.Connection, *folders: str) -> tuple[int, int]:
    """How many films and shows Plex lists, not evicted, in any of *folders*; and how many
    besides may be in them: of a library in one of them, at a path that cannot be placed. A
    folder no library is in may hold those of a library that has none."""
    asked = {os.path.normpath(f) for f in folders}
    mapped = stored_mapper(conn)
    libraries = _library_folders(conn)
    known = {row[0] for row in conn.execute("SELECT path FROM engine_root_folders")}
    known = {os.path.normpath(f) for f in known.union(*libraries.values())}
    ours = {lib for lib, own in libraries.items() if own & asked}
    here: set[str] = set()
    maybe: set[str] = set()
    for row in conn.execute(
        "SELECT COALESCE(show_rating_key, show_title, id), plex_library_id, file_path"
        f" FROM media_items WHERE file_path != '' AND {NOT_EVICTED}"
    ):
        title, library, path = str(row[0]), str(row[1]), os.path.normpath(row[2])
        there = os.path.normpath(mapped(path))
        if _under(path, asked) or _under(there, asked):
            here.add(title)
        # Nothing places it, and it is of a library that may be here.
        elif (
            there == path
            and not _under(path, known)
            and (library in ours or (not ours and library not in libraries))
        ):
            maybe.add(title)
    return len(here), len(maybe - here)


def may_hold(conn: sqlite3.Connection, *folders: str) -> bool:
    """Whether a title Plex lists is, or may be, in any of *folders*."""
    return has_titles(conn, *folders) or any(recorded(conn, *folders))
