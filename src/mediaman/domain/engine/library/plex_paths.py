"""Where what Plex lists is for mediaman: Plex may see a library folder at a path of its own.

Plex's folders of a library, as it last listed them, are mapped onto the root folder chosen for
it, as a scan found its files (``plex_folders``), and what a scan stores is mapped already. A
title's path that no such folder and no folder of mediaman's holds cannot be placed: it may be in
the folder of its own library, and a disk is protected as if it were.
"""

from __future__ import annotations

import os
import posixpath
import sqlite3
from collections.abc import Callable

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.library import on_disk, plex_folders
from mediaman.domain.engine.library.plex_folders import (
    Decisions,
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
    "found_mapper",
    "in_force",
    "is_in_library",
    "is_plexs_word",
    "libraries",
    "locations",
    "lost",
    "may_hold",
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


def in_force(conn: sqlite3.Connection) -> Decisions:
    """What the last scan decided, as far as it holds with the folders as they are now."""
    return plex_folders.in_force(libraries(conn), decided(conn))


def _as_they_read(conn: sqlite3.Connection, *, inside: bool = False) -> Decisions:
    return plex_folders.as_they_read(in_force(conn), _is_same_folder, inside=inside)


def _is_same_folder(one: str, other: str) -> bool:
    """Whether the two are one folder here, by a link."""
    found = on_disk.look_at_all([one, other], os.path.realpath, _LIVE_SECONDS)
    return one in found and found[one] == found.get(other)


def path_mapper(conn: sqlite3.Connection, library: str | None = None) -> PathMapper:
    """A path as Plex names it now, to where mediaman looks for it: before a scan has found a
    library's files, in the folder that reads as Plex's. Of *library*, or of the one Plex keeps
    in the folder the path is in."""
    decisions = _as_they_read(conn)
    if library is None:
        return plex_folders.ByFolder(decisions)
    return plex_folders.mapper_of(decisions, library)


def found_mapper(conn: sqlite3.Connection, library: str) -> PathMapper:
    """``path_mapper`` of *library* by nothing but what a scan has found."""
    return plex_folders.mapper_of(in_force(conn), library)


def found_back(conn: sqlite3.Connection, media_id: str) -> Callable[[str], str]:
    """Maps a path stored of a library item to the same as Plex names it."""
    row = conn.execute(
        "SELECT CAST(plex_library_id AS TEXT) FROM media_items WHERE id = ?", (media_id,)
    ).fetchone()
    found = decided(conn).get(row[0]) if row else None
    back = PathMapper((mine, theirs) for theirs, mine in found.rules) if found else PathMapper(())
    return lambda path: placed(back, path)


def lost(conn: sqlite3.Connection) -> Callable[[str, str], bool]:
    """Tells of a library's stored path, the second, whether its file cannot be placed: a scan
    looked for the library's files, and they are not where Plex says."""
    gone = {
        key: [*d.library.plex, *(mine for _, mine in d.rules)]
        for key, d in in_force(conn).items()
        if d.lost
    }
    return lambda key, path: _under(os.path.normpath(path), gone.get(key, ()))


def is_in_library(conn: sqlite3.Connection, library: str) -> Callable[[str], bool]:
    """Tells whether a stored path is in a folder the library is in now, as either names it; it
    is taken to be while Plex's folders of the library are not known."""
    folders = posix(locations(conn).get(library, []))
    if not folders:
        return lambda path: True
    if library in (now := decided(conn)):
        folders += [mine for _, mine in now[library].rules]
    return lambda path: _under(os.path.normpath(path), folders)


def is_plexs_word(conn: sqlite3.Connection, library: str) -> Callable[[str], bool]:
    """Tells whether a stored path of the library is as Plex names it, not one mediaman worked
    out: in one of Plex's own folders of it. So is every path of one no scan has asked of."""
    known = locations(conn)
    if library not in known and library not in decided(conn):
        return lambda path: True
    folders = posix(known.get(library, []))
    return lambda path: _under(os.path.normpath(path), folders)


def placed(mapper: PathMapper, path: str) -> str:
    """*path*, as Plex names it, where mediaman has it; just as it is where the two are the same
    or it cannot be told."""
    if ".." in path.split("/"):  # refused where it is used, so never made to look plain
        return path
    there = as_mediaman_sees(mapper, path)
    return there if there and there != posixpath.normpath(path) else path


def stored_mapper(conn: sqlite3.Connection) -> Callable[[str, str], str]:
    """Maps a path stored of a library, the first, to where mediaman looks for the file; one
    mapped already is left."""
    before, now = decided(conn), _as_they_read(conn)

    def mapped(library: str, path: str) -> str:
        mine = [folder for _, folder in before[library].rules] if library in before else []
        if _under(os.path.normpath(path), mine):
            return path
        return placed(plex_folders.mapper_of(now, library), path)

    return mapped


class ToPlex(PathMapper):
    """A path as mediaman names it, to the same as Plex does, by the folders as they are when
    asked."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        super().__init__(())
        self._connect = connect

    def map(self, remote_path: str) -> str:
        decisions = _as_they_read(self._connect(), inside=True).values()
        rules = {(mine, theirs) for d in decisions for theirs, mine in d.rules}
        return PathMapper(sorted(rules)).map(remote_path)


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
        there = os.path.normpath(mapped(library, path))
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
