"""Where what Plex lists is for mediaman: Plex may see a library folder at a path of its own.

Plex's folders of each library, as it last listed them, are mapped onto the root folder chosen
for the library. A title's path that no such folder and no folder of mediaman's holds cannot be
placed: it may be in the folder of its own library, and a disk is protected as if it were.
"""

from __future__ import annotations

import os
import posixpath
import sqlite3
from collections.abc import Callable, Iterable

from mediaman.domain.engine import config_store
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.shared.evicted import NOT_EVICTED, has_titles
from mediaman.shared.settings_reader import get_setting

#: The setting that keeps each library's folders as Plex last listed them, by library id.
LOCATIONS_KEY = "setup_plex_locations"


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


def posix(folders: list[str]) -> list[str]:
    """The folders written as POSIX paths; a Windows one cannot be mapped onto this machine."""
    return [f.rstrip("/") or "/" for f in folders if f.startswith("/")]


def plex_folder(folders: list[str], root: str) -> str | None:
    """Which of a library's folders, as Plex lists them, is the chosen *root*; None when none
    can be told. One folder is the root; of several, the one at the root's own path, else the
    one alone in sharing its last name."""
    if len(folders) == 1:
        return folders[0]
    if root in folders:
        return root
    named = [f for f in folders if posixpath.basename(f) == posixpath.basename(root)]
    return named[0] if len(named) == 1 else None


def _pairs(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """``(Plex's folder, mediaman's)`` of each library where the two differ.

    The folders are the ones Plex lists for the library, never guessed from where its titles
    sit: a library whose titles all share a subfolder would otherwise map that subfolder onto
    the root. A Windows folder is not mapped, so its files are skipped with the reason.
    """
    listed = locations(conn)
    roots = dict(conn.execute("SELECT id, path FROM engine_root_folders"))
    pairs = []
    for lib in config_store.list_library_settings(conn):
        root = roots.get(lib["root_folder_id"])
        if root is None:
            continue
        mine = root.rstrip("/") or "/"
        theirs = plex_folder(posix(listed.get(lib["plex_library_id"], [])), mine)
        if theirs is not None and theirs != mine:
            pairs.append((theirs, mine))
    return pairs


def path_mapper(conn: sqlite3.Connection) -> PathMapper:
    """A path as Plex names it, to the same as mediaman does."""
    return PathMapper(_pairs(conn))


class ToPlex(PathMapper):
    """A path as mediaman names it, to the same as Plex does, by the folders as they are when
    asked."""

    def __init__(self, connect: Callable[[], sqlite3.Connection]) -> None:
        super().__init__(())
        self._connect = connect

    def map(self, remote_path: str) -> str:
        return PathMapper((mine, theirs) for theirs, mine in _pairs(self._connect())).map(
            remote_path
        )


def as_mediaman_sees(mapper: PathMapper, path: str) -> str:
    """*path*, as Plex names it, where mediaman does; empty where that cannot be told."""
    try:
        return posixpath.normpath(mapper.map(posixpath.normpath(path)))
    except ValueError:
        return ""


def _under(path: str, folders: Iterable[str]) -> bool:
    return any(path == f or path.startswith(f.rstrip("/") + "/") for f in folders)


def _library_folders(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """The folders mediaman has each library in: its root folder, and the one set for its disk."""
    found: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT l.plex_library_id, r.path FROM engine_library_settings l"
        " JOIN engine_root_folders r ON r.id = l.root_folder_id"
    ):
        found.setdefault(str(row[0]), set()).add(os.path.normpath(row[1]))
    thresholds = get_setting(conn, "disk_thresholds", default={})
    for lib, cfg in thresholds.items() if isinstance(thresholds, dict) else ():
        path = cfg.get("path") if isinstance(cfg, dict) else None
        if isinstance(path, str) and path.strip():
            found.setdefault(str(lib), set()).add(os.path.normpath(path.strip()))
    return found


def recorded(conn: sqlite3.Connection, *folders: str) -> tuple[int, int]:
    """How many films and shows Plex lists, not evicted, in any of *folders*; and how many
    besides may be in them: of a library in one of them, at a path that cannot be placed. A
    folder no library is in may hold those of a library that has none."""
    asked = {os.path.normpath(f) for f in folders}
    mapper = path_mapper(conn)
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
        there = as_mediaman_sees(mapper, path)
        if _under(path, asked) or _under(there, asked):
            here.add(title)
        # Nothing places it, and it is of a library that may be here.
        elif (
            there in ("", path)
            and not _under(path, known)
            and (library in ours or (not ours and library not in libraries))
        ):
            maybe.add(title)
    return len(here), len(maybe - here)


def may_hold(conn: sqlite3.Connection, *folders: str) -> bool:
    """Whether a title Plex lists is, or may be, in any of *folders*."""
    return has_titles(conn, *folders) or any(recorded(conn, *folders))
