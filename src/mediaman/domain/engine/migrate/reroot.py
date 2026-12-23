"""Give the arrs' folders the names mediaman sees them by.

Sonarr and Radarr may mount the library somewhere else than mediaman does (``/tv`` for
them, ``/media/tv`` for mediaman and Plex). A root map pairs each arr prefix with
mediaman's: the arr data is renamed before it is adopted, and the engine's root folders
already adopted are renamed in place. A prefix matches whole path segments only, so
``/tv`` names ``/tv`` and ``/tv/anime`` but never ``/tvshows``; where two prefixes match,
the longer wins. Titles and files are stored relative to their root folder, so renaming
the root folders moves them all.

A pair may be one app's own: two apps, each in a container of its own, may both call their
library ``/media`` and mean two folders. One with no app counts for both.

The map a run that reads the apps used is remembered, and a later such run uses it whether it
is given again or not, else the apps' folders would come in as new root folders beside the
renamed ones. A later run may add pairs to it, as a second app brings folders of its own; a pair
kept may not be given another folder of mediaman's.
"""

from __future__ import annotations

import contextlib
import json
import math
import posixpath
import sqlite3
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from mediaman.domain.engine.library import on_disk, store
from mediaman.domain.engine.migrate.arr_read import (
    WINDOWS_WITH_SLASHES,
    as_the_app_writes_it,
    with_slashes,
)
from mediaman.platform.db import write_transaction

#: Whose folder a pair names: ``sonarr``'s, ``radarr``'s, or either's.
App = str | None
#: Their folder, mediaman's, and the app.
RootMap = list[tuple[str, str, App]]

_TITLES_OF = {"sonarr": "sonarr_series", "radarr": "radarr_movies"}
_APP_OF_KIND = {"tv": "sonarr", "anime": "sonarr", "movie": "radarr"}

#: The ``engine_meta`` key holding the root map last used, as JSON ``[[arr, ours, app], ...]``;
#: one of an earlier version has no app in its pairs.
ROOT_MAP_KEY = "migrate_root_map"
#: How many titles of a folder, spread over all of them, tell which folder here it is.
_SAMPLE = 20
_GOLDEN = (math.sqrt(5) - 1) / 2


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
    """Each ``THEIRS=MEDIAMAN`` pair, cleaned; each counts for both apps.

    Raises:
        RootMapRefused: a pair is not two absolute folders, or an arr prefix is given twice.
    """
    pairs: RootMap = []
    for value in values:
        arr, sep, ours = value.partition("=")
        if not sep:
            raise RootMapRefused(f"{value!r} is not THEIRS=MEDIAMAN.")
        pair = pair_of(arr, ours)
        if any(pair[0] == other for other, *_ in pairs):
            raise RootMapRefused(f"{as_the_app_writes_it(pair[0])} is mapped twice.")
        pairs.append(pair)
    return pairs


def pair_of(theirs: str, ours: str, app: App = None) -> tuple[str, str, App]:
    """One pair for a root map. Raises RootMapRefused unless both are absolute folders."""
    return (
        _clean(with_slashes(theirs.strip()), "The other app's folder"),
        _clean(ours, "mediaman's folder"),
        app,
    )


def _below(path: str, folder: str) -> str | None:
    """What follows *folder* in *path*, empty for the folder itself, or None where *path* is not
    in it. Windows tells no upper case from lower."""
    folder = folder.rstrip("/")
    start, rest = path[: len(folder)], path[len(folder) :]
    if WINDOWS_WITH_SLASHES.match(folder):
        start, folder = start.lower(), folder.lower()
    return rest if start == folder and rest[:1] in ("", "/") else None


def _match(path: str, pairs: RootMap, app: App) -> tuple[str, str, App] | None:
    """The pair of *app*'s, or of either's, with the longest prefix of *path*; its own first."""
    found = [p for p in pairs if p[2] in (None, app) and _below(path, p[0]) is not None]
    return max(found, key=lambda pair: (len(pair[0]), pair[2] is not None), default=None)


def map_path(path: str, pairs: RootMap, app: App) -> str:
    """*path*, as *app* names it, under mediaman's name for its folder, or as it is when no
    prefix matches."""
    clean = posixpath.normpath(path)
    found = _match(clean, pairs, app)
    return clean if found is None else f"{found[1]}{_below(clean, found[0])}"


def _with(kept: RootMap, pairs: RootMap) -> RootMap:
    """*kept* with *pairs* added, each in place of one for the same folder of the same app."""
    whole = {(arr, app): ours for arr, ours, app in [*kept, *pairs]}
    return [(arr, ours, app) for (arr, app), ours in whole.items()]


def _arr_paths(data: MutableMapping[str, Any]) -> Iterable[tuple[dict[str, Any], str, str]]:
    for app, key in _TITLES_OF.items():
        for folder in data.get(f"{app}_rootfolders") or []:
            yield folder, "path", app
        for title in data.get(key) or []:
            yield title, "path", app
            yield title, "rootFolderPath", app


def folders_to_look_at(
    conn: sqlite3.Connection, pairs: RootMap, data: Mapping[str, Any] | None = None
) -> set[str]:
    """Every folder a run with *pairs* asks the disk about: the engine's root folders, the
    apps', and mediaman's names for both. For the caller to look at before it writes, as a disk
    that hangs would else hold the database's write lock."""
    whole = _with(remembered_root_map(conn) if data is not None else [], pairs)
    named = {
        (path, _APP_OF_KIND[kind])
        for path, kind in conn.execute("SELECT path, kind FROM engine_root_folders")
    }
    for app in _TITLES_OF:
        for folder in (data or {}).get(f"{app}_rootfolders") or []:
            if isinstance(path := folder.get("path"), str) and path.startswith("/"):
                named.add((posixpath.normpath(path), app))
    mapped = {map_path(path, some, app) for path, app in named for some in (whole, pairs)}
    return {path for path, _ in named} | mapped | {ours for _, ours, _ in whole}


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
        rows = conn.execute(
            "SELECT id, path, kind FROM engine_root_folders ORDER BY path"
        ).fetchall()
        app_of = {row["id"]: _APP_OF_KIND[row["kind"]] for row in rows}
        every_root = [(row["id"], row["path"]) for row in rows]
        ours = _named_by_us(conn, every_root, data, kept or [], here)
        found = [
            (obj, name, value, app)
            for obj, name, app in _arr_paths(data or {})
            if isinstance(value := obj.get(name), str) and value.startswith("/")
        ]
        used = {
            hit[0]
            for path, app in [
                *((p, app_of[i]) for i, p in every_root if i not in ours),
                *((value, app) for *_, value, app in found),
            ]
            if (hit := _match(posixpath.normpath(path), pairs, app)) is not None
        }
        if unused := [as_the_app_writes_it(p[0]) for p in new_pairs if p[0] not in used]:
            raise RootMapRefused(
                f"Nothing is under {', '.join(unused)}: no root folder of the engine's"
                " and nothing the apps list. Check the folder, or whether it was renamed already."
            )
        if bad := [folder for _, folder, _ in new_pairs if not here.get(folder)]:
            raise RootMapRefused(
                f"{', '.join(bad)} is not a folder mediaman can see and write."
                " Check the path and the container's mounts."
            )
        renamed = [
            (root_id, path, path if root_id in ours else map_path(path, new_pairs, app_of[root_id]))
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
    for obj, name, value, app in found:
        obj[name] = map_path(value, pairs, app)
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
        if any(path == folder or path.startswith(folder + "/") for _, folder, _ in kept)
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
    if row is None:
        return []
    return [(arr, ours, app[0] if app else None) for arr, ours, *app in json.loads(row[0])]


def _remember(conn: sqlite3.Connection, pairs: RootMap) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
        (ROOT_MAP_KEY, json.dumps([list(pair) for pair in pairs])),
    )


def keep_root_map(conn: sqlite3.Connection, pairs: RootMap) -> tuple[RootMap, RootMap]:
    """The map for a run that reads the apps, and the part of it kept from the runs before:
    that part with *pairs* added, remembered; joins the caller's transaction. A pair of one
    app's own was proven by its files (``find_folders``), so it takes a kept one's place.

    Raises:
        RootMapRefused, writing nothing: *pairs* gives a kept prefix another folder, for no
            one app.
    """
    kept = remembered_root_map(conn)
    before: dict[str, set[str]] = {}
    for arr, ours, _ in kept:
        before.setdefault(arr, set()).add(ours)
    for_both = {arr: ours for arr, ours, app in pairs if app is None}
    if changed := [arr for arr, ours in for_both.items() if before.get(arr, {ours}) != {ours}]:
        given = " ".join(f"{arr}={ours}" for arr, ours, _ in kept)
        raise RootMapRefused(
            f"The other app's folders were mapped to mediaman's before, as {given}."
            f" {', '.join(changed)} cannot be mapped to another folder now (--root-map), or"
            " its titles would come in twice. Leave it as it was, or leave it out."
        )
    whole = _with(kept, pairs)
    if whole != kept:
        _remember(conn, whole)
    return whole, kept


def rename_kept_root_map(conn: sqlite3.Connection, pairs: RootMap) -> None:
    """After *pairs* renamed the root folders alone: the remembered map's folders renamed
    by them too, or *pairs* remembered where none was; joins the caller's transaction."""
    before = remembered_root_map(conn)
    renamed: RootMap = [(arr, map_path(ours, pairs, app), app) for arr, ours, app in before]
    _remember(conn, renamed or pairs)


def find_folders(
    conn: sqlite3.Connection, data: MutableMapping[str, Any], typed: RootMap
) -> tuple[RootMap, list[tuple[str, App]]]:
    """*typed* with a pair added for each of the apps' folders that is one of mediaman's own
    under another name, and those of the apps' folders, each with its app, that fit none. A
    folder that no title is in and that is not here is taken out of *data*. Call it with no write
    open.

    One of ours fits when at least half of the sample's files are in it, each at the same place
    below the folder and of the same size, and no other of ours holds half as many. The apps'
    own name for the folder comes first. Where no title has a file there is nothing to mistake:
    that name is taken where it is a folder here, else our only folder of the kind. The outer of
    two folders is looked for first, as where it is tells where the inner one may be.

    Raises:
        DiskSilent: a disk does not answer that may hold the files.
    """
    kept = remembered_root_map(conn)
    ours = conn.execute("SELECT path, kind FROM engine_root_folders ORDER BY path").fetchall()
    pairs: RootMap = list(typed)
    lost: list[tuple[str, App]] = []
    for app, key in _TITLES_OF.items():
        roots, folders = [], {}
        for root in data.get(f"{app}_rootfolders") or []:
            path = root.get("path")
            if isinstance(path, str) and path.startswith("/"):
                folders[posixpath.normpath(path)] = root
            else:
                roots.append(root)
        titles_in = _titles_in(folders, data.get(key) or [])
        for theirs in sorted(folders, key=len):
            named = map_path(theirs, _with(kept, pairs), app)
            titles = titles_in[theirs]
            if not titles and not on_disk.folders([named]):
                continue
            roots.append(folders[theirs])
            if not titles:
                continue
            said = _match(theirs, pairs, app)
            of_kind = [row["path"] for row in ours if _APP_OF_KIND[row["kind"]] == app]
            others = [path for path in of_kind if path != named]
            if said is not None and said[0] == theirs:
                others = []
            at = [f"{named}{_below(posixpath.normpath(t['path']), theirs)}" for t in titles]
            # A folder that overlaps ours is no root of its own: its titles must lie in ours.
            usable = _is_free(named, ours) or all(any(_below(p, o) for o in of_kind) for p in at)
            files = _some_files(data, app, titles, theirs)
            home = _home(files, named, others, named_usable=usable)
            if home is None:
                # Where the outer folder is may tell where this one is, so that one is asked for.
                if not any(_below(theirs, outer) and of == app for outer, of in lost):
                    lost.append((theirs, app))
            elif home != named:
                pairs.append((theirs, home, app))
        data[f"{app}_rootfolders"] = roots
    return pairs, lost


def _titles_in(
    folders: Iterable[str], titles: Iterable[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """The *titles* in each of *folders*, a title in the innermost that holds it."""
    held: dict[str, list[dict[str, Any]]] = {folder: [] for folder in folders}
    inner_first = sorted(held, key=len, reverse=True)
    for title in titles:
        path = posixpath.normpath(str(title.get("path") or ""))
        folder = next((f for f in inner_first if _below(path, f)), None)
        if folder is not None:
            held[folder].append(title)
    return held


def _is_free(folder: str, ours: list[sqlite3.Row]) -> bool:
    """Whether *folder* neither is, holds nor lies in one of *ours*."""
    return not any(
        _below(folder, row["path"]) is not None or _below(row["path"], folder) is not None
        for row in ours
    )


def _some_files(
    data: Mapping[str, Any], app: str, titles: list[dict[str, Any]], root: str
) -> dict[str, int]:
    """One file of up to ``_SAMPLE`` of *titles*, spread over them: its place in *root*, and its
    size. A file the app gives no size of would prove nothing, so it is not one."""
    files: dict[str, int] = {}
    # Steps of the golden ratio: however few are taken, they lie evenly over the whole.
    for n in sorted(range(len(titles)), key=lambda n: n * _GOLDEN % 1):
        title = titles[n]
        folder = _below(posixpath.normpath(title["path"]), root)
        for f in _files_of(data, app, title):
            name, size = f.get("relativePath"), f.get("size")
            if not isinstance(name, str) or not isinstance(size, int) or size <= 0:
                continue
            with contextlib.suppress(ValueError):
                files[store.clean_relative_path(f"{folder}/{name}".lstrip("/"))] = size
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


def _home(
    files: dict[str, int], named: str, others: list[str], *, named_usable: bool
) -> str | None:
    """Which of *named* and *others* holds *files*, or None where that cannot be told. Without
    files *named* is taken for being here, if it is *named_usable*. Raises DiskSilent where one
    that may be it does not answer: another may hold copies of them."""
    if not files:
        asked = [named, *others] if named_usable else others
        here, silent = on_disk.folders_and_silent(asked)
        if named in here:
            return named
        if silent:
            raise on_disk.DiskSilent(min(silent))
        return others[0] if len(others) == 1 and others[0] in here else None
    held: dict[str, int] = {}
    for folder in (named, *others):
        paths = {posixpath.join(folder, name): size for name, size in files.items()}
        held[folder] = len(files) - len(on_disk.unusable(folder, paths))
        if folder == named and held[folder] * 2 >= len(files):
            return named
    best = max(held, key=held.__getitem__)
    close = [folder for folder, n in held.items() if n * 2 >= held[best]]
    return best if held[best] * 2 >= len(files) and close == [best] else None
