"""Give the arrs' folders the names mediaman sees them by.

Sonarr and Radarr may mount the library somewhere else than mediaman does (``/tv`` for
them, ``/media/tv`` for mediaman and Plex). A root map pairs each arr prefix with
mediaman's: the arr data is renamed before it is adopted, and the engine's root folders
already adopted are renamed in place. A prefix matches whole path segments only, so
``/tv`` names ``/tv`` and ``/tv/anime`` but never ``/tvshows``; where two prefixes match,
the longer wins. Titles and files are stored relative to their root folder, so renaming
the root folders moves them all.

The map a run that reads the apps used is remembered, and a later such run uses it whether it
is given again or not, else the apps' folders would come in as new root folders beside the
renamed ones. A later run may add pairs to it, as a second app brings folders of its own; a pair
kept may not be given another folder of mediaman's.
"""

from __future__ import annotations

import contextlib
import json
import posixpath
import sqlite3
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from mediaman.domain.engine.library import on_disk, store
from mediaman.platform.db import write_transaction

RootMap = list[tuple[str, str]]

#: The ``engine_meta`` key holding the root map last used, as JSON ``[[arr, ours], ...]``.
ROOT_MAP_KEY = "migrate_root_map"
#: How many titles of a folder, spread over all of them, tell which folder here it is.
_SAMPLE = 20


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
    """Each ``THEIRS=MEDIAMAN`` pair, cleaned, longest arr prefix first.

    Raises:
        RootMapRefused: a pair is not two absolute folders, or an arr prefix is given twice.
    """
    pairs: dict[str, str] = {}
    for value in values:
        arr, sep, ours = value.partition("=")
        if not sep:
            raise RootMapRefused(f"{value!r} is not THEIRS=MEDIAMAN.")
        arr = _clean(arr, "The other app's folder")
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


def folders_to_look_at(
    conn: sqlite3.Connection, pairs: RootMap, data: Mapping[str, Any] | None = None
) -> set[str]:
    """Every folder a run with *pairs* asks the disk about: the engine's root folders, the
    apps', and mediaman's names for both. For the caller to look at before it writes, as a disk
    that hangs would else hold the database's write lock."""
    kept = remembered_root_map(conn) if data is not None else []
    whole = sorted({**dict(kept), **dict(pairs)}.items(), key=lambda p: len(p[0]), reverse=True)
    paths = {row[0] for row in conn.execute("SELECT path FROM engine_root_folders")}
    for app in ("sonarr", "radarr"):
        for folder in (data or {}).get(f"{app}_rootfolders") or []:
            if isinstance(path := folder.get("path"), str) and path.startswith("/"):
                paths.add(posixpath.normpath(path))
    mapped = {map_path(path, some) for path in paths for some in (whole, pairs)}
    return paths | mapped | {ours for _, ours in whole}


def apply_root_map(
    conn: sqlite3.Connection,
    pairs: RootMap,
    data: MutableMapping[str, Any] | None = None,
    kept: RootMap | None = None,
    here: Mapping[str, bool] | None = None,
) -> list[tuple[str, str]]:
    """Rename the engine's root folders on *conn*, and the folders in *data* (raw arr JSON
    as ``migrate`` reads it) in place, by *pairs*; returns each root folder renamed, as
    (old, new). Joins the caller's transaction.

    *kept* is the part of *pairs* an earlier run used: the root folders were renamed by it
    then, so it renames only *data* now, and nothing need be under it. *here* is what
    ``on_disk.folders`` found of ``folders_to_look_at``; looked for now when not given.

    Raises:
        RootMapRefused, changing nothing: a prefix matches no root folder and nothing in
            *data*; mediaman's folder of a pair is not a folder it can see and write; a
            renamed root folder is not a folder here, or would be, or hold, another one.
    """
    if not pairs:
        return []
    new_pairs = [pair for pair in pairs if pair not in (kept or [])]
    if here is None:
        here = on_disk.folders(folders_to_look_at(conn, pairs, data))
    with write_transaction(conn):
        every_root = [
            (row["id"], row["path"])
            for row in conn.execute("SELECT id, path FROM engine_root_folders ORDER BY path")
        ]
        ours = _named_by_us(conn, every_root, data, kept or [], here)
        found = [
            (obj, name, value)
            for obj, name in _arr_paths(data or {})
            if isinstance(value := obj.get(name), str) and value.startswith("/")
        ]
        used = {
            hit[0]
            for path in [p for i, p in every_root if i not in ours] + [v for *_, v in found]
            if (hit := _match(posixpath.normpath(path), pairs)) is not None
        }
        if unused := [arr for arr, _ in new_pairs if arr not in used]:
            raise RootMapRefused(
                f"Nothing is under {', '.join(unused)}: no root folder of the engine's"
                " and nothing the apps list. Check the folder, or whether it was renamed already."
            )
        if bad := [folder for _, folder in new_pairs if not here.get(folder)]:
            raise RootMapRefused(
                f"{', '.join(bad)} is not a folder mediaman can see and write."
                " Check the path and the container's mounts."
            )
        renamed = [
            (root_id, path, path if root_id in ours else map_path(path, new_pairs))
            for root_id, path in every_root
        ]
        moved = [(root_id, path, new) for root_id, path, new in renamed if new != path]
        if missing := [new for *_, new in moved if not here.get(new)]:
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


def _named_by_us(
    conn: sqlite3.Connection,
    roots: list[tuple[int, str]],
    data: MutableMapping[str, Any] | None,
    kept: RootMap,
    here: Mapping[str, bool],
) -> set[int]:
    """The root folders already under mediaman's own name, which a map for the apps' folders
    must not rename: those an earlier map led to, and, in a run that reads the apps, a folder
    that is here and holds no title of an app being read, as one a person chose. An app may
    well name its folders as mediaman names others."""
    ours = {
        root_id
        for root_id, path in roots
        if any(path == folder or path.startswith(folder + "/") for _, folder in kept)
    }
    if data is None:
        return ours
    for root_id, path in roots:
        theirs = any(
            conn.execute(
                f"SELECT 1 FROM {table} t JOIN arr_id_map m ON m.engine_id = t.id"
                " AND m.service = ? AND m.arr_kind = ? WHERE t.root_folder_id = ? LIMIT 1",
                (app, kind, root_id),
            ).fetchone()
            for app, kind, table in (
                ("sonarr", "series", "engine_series"),
                ("radarr", "movie", "engine_movies"),
            )
            if data.get(f"{app}_rootfolders")
        )
        if not theirs and path in here:
            ours.add(root_id)
    return ours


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


def keep_root_map(conn: sqlite3.Connection, pairs: RootMap) -> tuple[RootMap, RootMap]:
    """The map for a run that reads the apps, and the part of it kept from the runs before:
    that part with *pairs* added, remembered; joins the caller's transaction.

    Raises:
        RootMapRefused, writing nothing: *pairs* gives a kept prefix another folder.
    """
    kept = remembered_root_map(conn)
    before = dict(kept)
    if changed := [arr for arr, ours in pairs if before.get(arr, ours) != ours]:
        given = " ".join(f"{arr}={ours}" for arr, ours in kept)
        raise RootMapRefused(
            f"The other app's folders were mapped to mediaman's before, as {given}."
            f" {', '.join(changed)} cannot be mapped to another folder now (--root-map), or"
            " its titles would come in twice. Leave it as it was, or leave it out."
        )
    whole = sorted({**before, **dict(pairs)}.items(), key=lambda pair: len(pair[0]), reverse=True)
    if len(whole) > len(kept):
        _remember(conn, whole)
    return whole, kept


def rename_kept_root_map(conn: sqlite3.Connection, pairs: RootMap) -> None:
    """After *pairs* renamed the root folders alone: the remembered map's folders renamed
    by them too, or *pairs* remembered where none was; joins the caller's transaction."""
    before = remembered_root_map(conn)
    _remember(conn, [(arr, map_path(ours, pairs)) for arr, ours in before] if before else pairs)


def find_folders(
    conn: sqlite3.Connection, data: MutableMapping[str, Any], typed: RootMap
) -> tuple[RootMap, list[str]]:
    """*typed* with a pair added for each of the apps' folders that is one of mediaman's own
    under another name, and those of the apps' folders that fit none. A folder that no title is
    in and that is not here is taken out of *data*. Call it with no write open.

    One of ours fits when at least half of the sample's files are in it, each at the same place
    below the folder and of the same size, and no other of ours holds half as many. The apps'
    own name for the folder comes first. Where no title has a file there is nothing to mistake:
    that name is taken where it is a folder here, else our only folder of the kind.

    Raises:
        DiskSilent: nothing fits, and a disk that was asked does not answer.
    """
    known = sorted(
        {**dict(remembered_root_map(conn)), **dict(typed)}.items(),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    ours = conn.execute("SELECT path, kind FROM engine_root_folders ORDER BY path").fetchall()
    pairs, lost = dict(typed), []
    for app, key, kinds in (
        ("sonarr", "sonarr_series", ("tv", "anime")),
        ("radarr", "radarr_movies", ("movie",)),
    ):
        roots = []
        for root in data.get(f"{app}_rootfolders") or []:
            path = root.get("path")
            if not isinstance(path, str) or not path.startswith("/"):
                roots.append(root)
                continue
            theirs = posixpath.normpath(path)
            below = theirs.rstrip("/") + "/"
            titles = [
                title
                for title in data.get(key) or []
                if posixpath.normpath(str(title.get("path") or "")).startswith(below)
            ]
            named = map_path(theirs, known)
            if not titles:
                if on_disk.folders([named]):
                    roots.append(root)
                continue
            roots.append(root)
            others = [row["path"] for row in ours if row["kind"] in kinds and row["path"] != named]
            if _match(theirs, known):
                others = []
            home = _home(_some_files(data, app, titles, below), named, others)
            if home is None:
                lost.append(theirs)
            elif home != named:
                pairs[theirs] = home
        data[f"{app}_rootfolders"] = roots
    return sorted(pairs.items(), key=lambda pair: len(pair[0]), reverse=True), lost


def _some_files(
    data: Mapping[str, Any], app: str, titles: list[dict[str, Any]], below: str
) -> dict[str, int]:
    """One file of up to ``_SAMPLE`` of *titles*, spread over them: its place in the folder,
    and its size. A file the app gives no size of would prove nothing, so it is not one."""
    files: dict[str, int] = {}
    step = max(1, len(titles) // _SAMPLE)
    for title in (title for first in range(step) for title in titles[first::step]):
        folder = posixpath.normpath(title["path"])[len(below) :]
        for f in _files_of(data, app, title):
            name, size = f.get("relativePath"), f.get("size")
            if not isinstance(name, str) or not isinstance(size, int) or size <= 0:
                continue
            with contextlib.suppress(ValueError):
                files[store.clean_relative_path(f"{folder}/{name}")] = size
                break
        if len(files) == _SAMPLE:
            break
    return files


def _files_of(data: Mapping[str, Any], app: str, title: dict[str, Any]) -> list[dict[str, Any]]:
    if app == "radarr":
        f = title.get("movieFile") or (data.get("radarr_moviefiles") or {}).get(title.get("id"))
        return [f] if f else []
    if (title.get("statistics") or {}).get("episodeFileCount") == 0:
        return []
    return (data.get("sonarr_episodefiles") or {}).get(title.get("id")) or []


def _home(files: dict[str, int], named: str, others: list[str]) -> str | None:
    """Which of *named* and *others* holds *files*, or None where that cannot be told."""
    if not files:
        here = on_disk.folders([named, *others])
        if named in here:
            return named
        return others[0] if len(others) == 1 and others[0] in here else None
    held: dict[str, int] = {}
    silent = None
    for folder in (named, *others):
        paths = {posixpath.join(folder, name): size for name, size in files.items()}
        try:
            held[folder] = len(files) - len(on_disk.unusable(folder, paths))
        except on_disk.DiskSilent as exc:
            silent = exc
            continue
        if folder == named and held[folder] * 2 >= len(files):
            return named
    best = max(held, key=held.__getitem__, default="")
    if best and held[best] * 2 >= len(files):
        close = [folder for folder, n in held.items() if n * 2 >= held[best]]
        return best if close == [best] else None
    if silent is not None:
        raise silent
    return None
