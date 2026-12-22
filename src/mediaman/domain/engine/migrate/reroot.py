"""Give the arrs' folders the names mediaman sees them by.

Sonarr and Radarr may mount the library somewhere else than mediaman does (``/tv`` for
them, ``/media/tv`` for mediaman and Plex). A root map pairs each arr prefix with
mediaman's: the arr data is renamed before it is adopted, and the engine's root folders
already adopted are renamed in place. A prefix matches whole path segments only, so
``/tv`` names ``/tv`` and ``/tv/anime`` but never ``/tvshows``; where two prefixes match,
the longer wins. Titles and files are stored relative to their root folder, so renaming
the root folders moves them all.

The map a run that reads the apps used is remembered: a later such run must give the same,
else the apps' folders would come in as new root folders beside the renamed ones.
"""

from __future__ import annotations

import json
import os
import posixpath
import sqlite3
from collections.abc import Iterable, MutableMapping
from typing import Any

from mediaman.platform.db import write_transaction

RootMap = list[tuple[str, str]]

#: The ``engine_meta`` key holding the root map last used, as JSON ``[[arr, ours], ...]``.
ROOT_MAP_KEY = "migrate_root_map"


class RootMapRefused(ValueError):
    """The root map cannot be used; nothing was changed. The text says why."""


def _clean(path: str, what: str) -> str:
    path = path.strip()
    if not path.startswith("/") or ".." in path.split("/"):
        raise RootMapRefused(f"{what} {path!r} is not an absolute path.")
    clean = posixpath.normpath(path)
    if clean in ("/", "//"):
        raise RootMapRefused(f"{what} {path!r} would rename every folder.")
    return clean


def parse_root_map(values: Iterable[str]) -> RootMap:
    """Each ``ARR=MEDIAMAN`` pair, cleaned, longest arr prefix first.

    Raises:
        RootMapRefused: a pair is not two absolute folders, or an arr prefix is given twice.
    """
    pairs: dict[str, str] = {}
    for value in values:
        arr, sep, ours = value.partition("=")
        if not sep:
            raise RootMapRefused(f"{value!r} is not ARR=MEDIAMAN.")
        arr = _clean(arr, "The arr folder")
        if arr in pairs:
            raise RootMapRefused(f"{arr} is mapped twice.")
        pairs[arr] = _clean(ours, "mediaman's folder")
    return sorted(pairs.items(), key=lambda pair: len(pair[0]), reverse=True)


def _match(path: str, pairs: RootMap) -> tuple[str, str] | None:
    for arr, ours in pairs:
        if path == arr or path.startswith(arr + "/"):
            return arr, ours
    return None


def map_path(path: str, pairs: RootMap) -> str:
    """*path* under mediaman's name for its folder, or as it is when no prefix matches."""
    clean = posixpath.normpath(path)
    found = _match(clean, pairs)
    return clean if found is None else found[1] + clean[len(found[0]) :]


def _arr_paths(data: MutableMapping[str, Any]) -> Iterable[tuple[dict[str, Any], str]]:
    for app in ("sonarr", "radarr"):
        for folder in data.get(f"{app}_rootfolders") or []:
            yield folder, "path"
    for key in ("sonarr_series", "radarr_movies"):
        for title in data.get(key) or []:
            yield title, "path"
            yield title, "rootFolderPath"


def apply_root_map(
    conn: sqlite3.Connection, pairs: RootMap, data: MutableMapping[str, Any] | None = None
) -> list[tuple[str, str]]:
    """Rename the engine's root folders on *conn*, and the folders in *data* (raw arr JSON
    as ``migrate`` reads it) in place, by *pairs*; returns each root folder renamed, as
    (old, new). Joins the caller's transaction.

    Raises:
        RootMapRefused, changing nothing: a prefix matches no root folder and nothing in
            *data*; mediaman's folder of a pair is not a folder it can see and write; a
            renamed root folder is not a folder here, or would be, or hold, another one.
    """
    if not pairs:
        return []
    with write_transaction(conn):
        roots = [
            (row["id"], row["path"])
            for row in conn.execute("SELECT id, path FROM engine_root_folders ORDER BY path")
        ]
        found = [
            (obj, name, value)
            for obj, name in _arr_paths(data or {})
            if isinstance(value := obj.get(name), str) and value.startswith("/")
        ]
        used = {
            hit[0]
            for path in [p for _, p in roots] + [v for *_, v in found]
            if (hit := _match(posixpath.normpath(path), pairs)) is not None
        }
        if unused := [arr for arr, _ in pairs if arr not in used]:
            raise RootMapRefused(
                f"Nothing is under {', '.join(unused)}: no root folder of the engine's"
                " and nothing the apps list. Check the folder, or whether it was renamed already."
            )
        if bad := [ours for _, ours in pairs if not _writable(ours)]:
            raise RootMapRefused(
                f"{', '.join(bad)} is not a folder mediaman can see and write."
                " Check the path and the container's mounts."
            )
        renamed = [(root_id, path, map_path(path, pairs)) for root_id, path in roots]
        moved = [(root_id, path, new) for root_id, path, new in renamed if new != path]
        if missing := [new for *_, new in moved if not _writable(new)]:
            raise RootMapRefused(
                f"{', '.join(missing)} is not a folder mediaman can see and write."
                " Check the path and the container's mounts."
            )
        _refuse_overlaps([new for *_, new in renamed])
        # Moved out of the way first, so a root may take the name another root gives up.
        conn.executemany(
            "UPDATE engine_root_folders SET path = '//renaming/' || id WHERE id = ?",
            [(root_id,) for root_id, *_ in moved],
        )
        conn.executemany(
            "UPDATE engine_root_folders SET path = ? WHERE id = ?",
            [(new, root_id) for root_id, _, new in moved],
        )
    for obj, name, value in found:
        obj[name] = map_path(value, pairs)
    return [(path, new) for _, path, new in moved]


def _writable(path: str) -> bool:
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


def _refuse_overlaps(paths: list[str]) -> None:
    for n, path in enumerate(paths):
        for other in paths[n + 1 :]:
            a, b = path.rstrip("/") + "/", other.rstrip("/") + "/"
            if a.startswith(b) or b.startswith(a):
                raise RootMapRefused(
                    f"Root folders {path} and {other} would be the same folder or one inside"
                    " the other. Remove the one not used in Settings, Quality & Files first."
                )


def remembered_root_map(conn: sqlite3.Connection) -> RootMap:
    """The root map a run that read the apps last used; empty when none was."""
    row = conn.execute("SELECT value FROM engine_meta WHERE key = ?", (ROOT_MAP_KEY,)).fetchone()
    return [] if row is None else [(arr, ours) for arr, ours in json.loads(row[0])]


def _remember(conn: sqlite3.Connection, pairs: RootMap) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
        (ROOT_MAP_KEY, json.dumps([list(pair) for pair in pairs])),
    )


def keep_root_map(conn: sqlite3.Connection, pairs: RootMap) -> None:
    """Remember *pairs* for a run that reads the apps; joins the caller's transaction.

    Raises:
        RootMapRefused, writing nothing: another map was used before, *pairs* empty included.
    """
    before = remembered_root_map(conn)
    if before and set(before) != set(pairs):
        given = " ".join(f"{arr}={ours}" for arr, ours in before)
        raise RootMapRefused(
            f"Sonarr's and Radarr's folders were mapped to mediaman's before, as {given}."
            " Give that same folder map again (--root-map), or their folders would come in"
            " as new root folders."
        )
    if pairs and not before:
        _remember(conn, pairs)


def rename_kept_root_map(conn: sqlite3.Connection, pairs: RootMap) -> None:
    """After *pairs* renamed the root folders alone: the remembered map's folders renamed
    by them too, or *pairs* remembered where none was; joins the caller's transaction."""
    before = remembered_root_map(conn)
    _remember(conn, [(arr, map_path(ours, pairs)) for arr, ours in before] if before else pairs)
