"""What a delete removes, worked out once before anything goes: a person's and the evictor's
alike.

``plan_removal`` reads the library, the download engine's record and the disk, and names each file
that goes, with its size. Only a title's own files go: those Plex lists for it, and those the
engine recorded for the title with its ids. A folder alone makes no file a title's.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from mediaman.domain.engine.api import Engine, MediaFile, Title, TitleKey
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_others_paths
from mediaman.platform.storage import (
    Stamp,
    file_stamp,
    folded,
    path_on_delete_root_device,
    path_within_delete_roots,
    unavailable_folder,
)


class RemovalRefused(Exception):
    """Nothing may be removed, for *media_id*; the message says why, to follow "Not deleted: ".
    ``plain`` says it to a person, with no path; ``changed``, that a file is not of the size on
    record for it."""

    def __init__(self, media_id: str, why: str, plain: str = "", *, changed: bool = False) -> None:
        super().__init__(why)
        self.media_id = media_id
        self.plain = plain or why
        self.changed = changed


class RemovalItem(NamedTuple):
    """A library item about to be removed."""

    media_id: str
    movie: bool
    tmdb_id: int | None
    tvdb_id: int | None
    #: None for a movie.
    season: int | None
    #: The files Plex lists for it.
    paths: list[str]
    #: The files a delete of it that was cut short was to remove.
    recorded: tuple[str, ...] = ()


class PlannedFile(NamedTuple):
    """A file on disk that goes with the item *media_id*, its sidecars with it."""

    media_id: str
    path: str
    size_bytes: int
    stamp: Stamp


class EngineTarget(NamedTuple):
    """The movie or season of the engine that an item is, which it forgets once the files are gone."""

    media_id: str
    key: TitleKey
    season: int | None
    #: Files it has on record that are on no disk any more and that Plex does not list.
    absent: tuple[str, ...]


@dataclass(frozen=True)
class RemovalPlan:
    #: Every file that goes. One that belongs to two items goes with the last of them.
    files: tuple[PlannedFile, ...]
    #: Per item, the files Plex lists that are not on disk, and that this delete did not remove.
    missing: dict[str, tuple[str, ...]]
    targets: tuple[EngineTarget, ...]
    #: Files of the items that also hold an episode of a season that stays, so they stay too.
    shared: frozenset[str]
    #: Files of the items that another library item lists too, or, of those a delete cut short
    #: recorded, that the engine has for something else now: they stay.
    used_elsewhere: frozenset[str]
    #: Every path near these files that may not be removed.
    protected: frozenset[str]

    @property
    def stays(self) -> frozenset[str]:
        return self.shared | self.used_elsewhere

    def of(self, media_id: str) -> tuple[PlannedFile, ...]:
        return tuple(f for f in self.files if f.media_id == media_id)


def _plain(path: str) -> str:
    return str(Path(path))


type _File = tuple[object, ...]


def _file(path: str) -> _File:
    """What one file has in common however *path* is spelled: its folder and itself as the disk
    knows them, and its name, which tells two hard links apart. By its spelling alone where
    there is nothing on the disk to go by."""
    folder, name = os.path.split(path)
    try:
        inode = os.lstat(path).st_ino
    except OSError:
        inode = None
    try:
        at = os.stat(folder)
    except OSError:
        return folded(os.path.realpath(folder)), inode, folded(name)
    return at.st_dev, at.st_ino, inode, folded(name)


def _is_in(path: str, folder: str) -> bool:
    """Whether *path* is below *folder*, links followed, however either is spelled."""
    inside, above = (Path(os.path.realpath(p)) for p in (os.path.dirname(path), folder))
    if inside == above or above in inside.parents:
        return True
    same = Path(*inside.parts[: len(above.parts)])
    try:
        return folded(str(same)) == folded(str(above)) and os.path.samefile(same, above)
    except OSError:
        return False


def why_not_deletable(path: str, allowed_roots: list[str]) -> tuple[str, str] | None:
    """Why ``delete_tracked_files`` would refuse or fail to remove *path*, for the log and in
    plain words, or None when it would not. Read before anything is removed or forgotten, so a title is never left half gone.
    """
    if not path_within_delete_roots(path, allowed_roots):
        return (
            f"{path} is not inside a delete folder",
            "one of its files is outside the folders mediaman may delete from",
        )
    if os.path.islink(path):
        return f"{path} is a symlink", "one of its files is only a link to a file elsewhere"
    if os.path.lexists(path) and not os.path.isfile(path):
        return (
            f"{path} is not a regular file",
            "where one of its files should be there is something else, such as a folder",
        )
    if not path_on_delete_root_device(path, allowed_roots):
        return (
            f"{path} is on another disk than its delete folder",
            "one of its files is on another disk than the folder mediaman may delete from",
        )
    folder = os.path.dirname(path)
    if os.path.lexists(path) and not os.access(folder, os.W_OK | os.X_OK):
        return (
            f"mediaman cannot remove files in {folder}: it is not allowed to write there",
            "mediaman is not allowed to change the folder its files are in",
        )
    return None


def _is_title(item: RemovalItem, title: Title, recorded: Iterable[MediaFile]) -> bool:
    """Whether the engine's *title* is the *item*: by their ids, or, where they have none to
    compare, by a file both have."""
    pairs: list[tuple[int | None, int | None]] = [(item.tmdb_id, title.key.tmdb_id)]
    if not item.movie:
        pairs.append((item.tvdb_id, title.tvdb_id))
    known = [mine == theirs for mine, theirs in pairs if mine is not None and theirs is not None]
    if known:
        return any(known)
    return _has_one_of(item, recorded)


def _has_one_of(item: RemovalItem, recorded: Iterable[MediaFile]) -> bool:
    return not {_file(f.path) for f in recorded}.isdisjoint(map(_file, item.paths))


def _engine_files(
    engine: Engine, items: Sequence[RemovalItem]
) -> tuple[dict[str, tuple[Title, tuple[MediaFile, ...]]], set[_File], set[str]]:
    """What the engine holds of each item, by its id; which of those files also hold an episode
    of a season not among *items*; and the items whose file it has for a title of other ids.

    A title is an item's only when its folder holds a file Plex lists: one found by its id
    alone is another copy, elsewhere, which stays as it is.
    """
    found: dict[str, tuple[Title, tuple[MediaFile, ...]]] = {}
    seasons: dict[TitleKey, set[int | None]] = {}
    whole: dict[TitleKey, tuple[MediaFile, ...]] = {}
    contradicts: set[str] = set()
    for item in items:
        title = engine.title_for(
            "movie" if item.movie else "tv",
            tmdb_id=item.tmdb_id,
            tvdb_id=item.tvdb_id,
            path=item.paths[0] if item.paths else None,
        )
        if title is None or not title.folder:
            continue
        if not any(_is_in(path, folder) for folder in title.folders for path in item.paths):
            continue
        recorded = whole.setdefault(title.key, engine.files_of(title.key))
        if not _is_title(item, title, recorded):
            if _has_one_of(item, recorded):
                contradicts.add(item.media_id)
            continue
        try:
            files = engine.files_of(title.key, item.season)
        except ValueError:
            # A season the engine does not have: there is nothing of it to forget.
            continue
        found[item.media_id] = title, files
        seasons.setdefault(title.key, set()).add(item.season)
    shared = {
        _file(f.path)
        for key, closing in seasons.items()
        if key.kind == "tv"
        for f in whole[key]
        if any(episode.season not in closing for episode in f.episodes)
    }
    return found, shared, contradicts


def listed_for_another(
    conn: sqlite3.Connection, path: str, *, movie: bool, tmdb_id: int, tvdb_id: int | None
) -> bool:
    """Whether the library lists the file at *path* for a title that is not the one of these ids;
    an item with no ids tells nothing."""
    own = [
        row["id"]
        for row in conn.execute("SELECT id, media_type, tmdb_id, tvdb_id FROM media_items")
        if (row["tmdb_id"] is None and row["tvdb_id"] is None)
        or (
            (row["media_type"] == "movie") == movie
            and (row["tmdb_id"] == tmdb_id or (tvdb_id is not None and row["tvdb_id"] == tvdb_id))
        )
    ]
    file = _file(path)
    return any(_file(other) == file for other in fetch_others_paths(conn, [path], own))


def _planned(media_id: str, path: str) -> PlannedFile | None:
    try:
        stamp = file_stamp(path)
        if stamp is None:
            return None
        return PlannedFile(media_id, _plain(path), os.lstat(path).st_size, stamp)
    except OSError as exc:
        raise RemovalRefused(
            media_id, f"{path} could not be read ({exc})", "one of its files could not be read"
        ) from exc


def _held_as_plex_names(conn: sqlite3.Connection, items: Sequence[RemovalItem]) -> set[_File]:
    """The files of *items*, at a path mediaman worked out, that an item of another library has
    at the path Plex gives, as its library is not mapped."""
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import plex_paths

    own = {item.media_id for item in items}
    held: set[_File] = set()
    for item in items:
        to_plex = plex_paths.found_back(conn, item.media_id)
        names = {there: path for path in item.paths if (there := to_plex(path)) != path}
        if not names:
            continue
        for other, name in conn.execute(
            "SELECT DISTINCT mi.id, json_extract(j.value, '$.path') AS name FROM media_items mi, "
            "json_each(CASE WHEN json_valid(mi.tracked_files) THEN mi.tracked_files ELSE '[]' END)"
            " j WHERE j.type = 'object' AND name IN (SELECT value FROM json_each(?))",
            (json.dumps(list(names)),),
        ).fetchall():
            if other not in own and plex_paths.found_back(conn, other)(name) == name:
                held.add(_file(names[name]))
    return held


def _left_behind(conn: sqlite3.Connection, item: RemovalItem) -> dict[_File, str]:
    """The files of the title itself that could not be deleted from a disk that was emptied, and
    the disk's name."""
    slots = (
        "SELECT id FROM engine_movies WHERE tmdb_id = ? AND ? IS NULL"
        if item.movie
        else "SELECT e.id FROM engine_episodes e JOIN engine_series s ON s.id = e.series_id"
        " WHERE s.tmdb_id = ? AND e.season_number = ?"
    )
    return {
        _file(path): name
        for path, name in conn.execute(
            "SELECT f.path, d.name FROM engine_parted_files p"  # nosec B608
            " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
            " JOIN engine_root_folders r ON r.id = f.root_folder_id"
            " JOIN engine_disks d ON d.id = r.disk_id"
            f" WHERE p.why = 'left' AND p.kind = ? AND p.slot_id IN ({slots})",
            ("movie" if item.movie else "episode", item.tmdb_id, item.season),
        )
    }


def _other_than_plexs(
    conn: sqlite3.Connection,
    item: RemovalItem,
    held: tuple[Title, tuple[MediaFile, ...]] | None,
) -> Callable[[PlannedFile], bool]:
    """Tells of a file that goes with the item whether it may be another than the one Plex lists:
    of another size than Plex gives, or, where mediaman worked out the path, of none it gives.
    One the engine put there for the title, in this library, since Plex read it is known by the
    engine's own record, as is one Plex does not list. A delete that was cut short tells its
    files by their stamps instead."""
    if item.recorded:
        return lambda file: False
    # Imported where used: an app that starts with downloads off loads no engine code.
    from mediaman.domain.engine.library import plex_paths

    row = conn.execute(
        "SELECT CAST(plex_library_id AS TEXT), tracked_files FROM media_items WHERE id = ?",
        (item.media_id,),
    ).fetchone()
    if row is None:
        return lambda file: False
    sizes = {
        _plain(file["path"]): file.get("size")
        for file in json.loads(row[1] or "[]")
        if isinstance(file, dict) and isinstance(file.get("path"), str)
    }
    is_plexs_word = plex_paths.is_plexs_word(conn, row[0])
    title, files = held or (None, ())
    recorded = {_file(f.path): f.size_bytes for f in files}
    newer = recorded if title and title.library_id == row[0] else {}

    def is_another(file: PlannedFile) -> bool:
        if file.path not in sizes:
            return recorded.get(_file(file.path)) not in (None, 0, file.size_bytes)
        size = sizes[file.path]
        if size == file.size_bytes or newer.get(_file(file.path)) == file.size_bytes:
            return False
        return bool(size) or not is_plexs_word(file.path)

    return is_another


def plan_removal(
    conn: sqlite3.Connection,
    engine: Engine,
    items: Sequence[RemovalItem],
    allowed_roots: list[str],
    *,
    removed: Collection[str] = (),
) -> RemovalPlan:
    """Work out every file that goes with *items*, and its size on disk; changes nothing.

    *removed* are the files an earlier try of the same delete is known to have removed.

    Raises:
        RemovalRefused: when a file may not go, may be another title's, or cannot be told.
        EngineError: when the engine cannot be asked.
    """
    held, shared, contradicts = _engine_files(engine, items)
    gone = {_file(path) for path in removed}
    listed = {item.media_id: {_file(p): p for p in item.paths} for item in items}
    recorded = {
        item.media_id: {_file(f.path): f.path for f in held[item.media_id][1]}
        if item.media_id in held
        else {}
        for item in items
    }
    own = [path for one in (listed, recorded) for files in one.values() for path in files.values()]
    own += [path for item in items for path in item.recorded]
    names = {folded(os.path.basename(path)) for path in own}
    folders = {folded(os.path.dirname(path)) for path in own}
    ours = {real for files in recorded.values() for real in files}
    # Telling a file reads the disk, so only those that may be one of these are told.
    others = [
        path
        for path in engine.imported_at()
        if folded(os.path.basename(path)) in names or folded(os.path.dirname(path)) in folders
    ]
    of_other_titles = {path for path in others if _file(path) not in ours}
    of_other_items = fetch_others_paths(conn, own, [item.media_id for item in items])
    taken = {_file(path) for path in of_other_titles}
    elsewhere = {_file(path) for path in own}.intersection(
        _file(path) for path in of_other_items if folded(os.path.basename(path)) in names
    )
    elsewhere |= _held_as_plex_names(conn, items)
    protected = of_other_titles | of_other_items | {p for p in own if _file(p) in shared}

    planned: dict[_File, PlannedFile] = {}
    missing: dict[str, tuple[str, ...]] = {}
    targets = []
    for item in items:
        mine, engines = listed[item.media_id], recorded[item.media_id]
        if mine and mine.keys() <= shared:
            raise RemovalRefused(
                item.media_id, "every file of it also holds episodes of another season, which stays"
            )
        if mine and mine.keys() <= shared | elsewhere:
            raise RemovalRefused(item.media_id, "another title uses its files, so they stay")
        if item.media_id in contradicts:
            raise RemovalRefused(
                item.media_id,
                "Plex and mediaman take it for two different titles; correct its match in Plex "
                "and scan the library again, and it can be deleted",
            )
        if theirs := {real: path for real, path in mine.items() if real in taken - shared}:
            first, left = next(iter(theirs)), _left_behind(conn, item)
            if theirs.keys() <= left.keys():
                disk = left[first]
                raise RemovalRefused(
                    item.media_id,
                    f"an old copy of it is still on {disk} and can’t be deleted from there; "
                    f"unplug {disk}, and it can be deleted",
                )
            raise RemovalRefused(
                item.media_id,
                f"the download engine has {os.path.basename(theirs[first])} on record for another "
                "title, or is replacing it just now",
            )
        is_another = _other_than_plexs(conn, item, held.get(item.media_id))
        lost: dict[_File, str] = {}
        extra = False
        for real, path in {**engines, **mine}.items():
            if real in shared or real in elsewhere:
                continue
            if (refusal := why_not_deletable(path, allowed_roots)) is not None:
                raise RemovalRefused(item.media_id, *refusal)
            file = _planned(item.media_id, path)
            if file is not None:
                if is_another(file):
                    raise RemovalRefused(
                        item.media_id,
                        f"{path} is not of the size on record, so it may be another file",
                        "one of its files is not of the size on record, so it may be another; "
                        "have Plex scan the library, and it can be deleted after the next sync",
                        changed=True,
                    )
                planned[real] = file
                extra = extra or real not in mine
            elif real in gone:
                continue
            elif (folder := unavailable_folder(path, allowed_roots)) is not None:
                raise RemovalRefused(
                    item.media_id,
                    f"{folder} is empty or not mounted, so mediaman cannot tell what is on disk",
                    "its folder is empty or not mounted, so mediaman cannot tell what is on disk",
                )
            elif real in mine:
                lost[real] = _plain(path)
        if lost and extra:
            raise RemovalRefused(
                item.media_id,
                "its files changed since the last library scan, which must find them first",
            )
        missing[item.media_id] = tuple(lost.values())
        if item.media_id in held:
            on_record = planned.keys() | lost.keys() | shared | elsewhere
            absent = tuple(path for real, path in engines.items() if real not in on_record)
            targets.append(
                EngineTarget(item.media_id, held[item.media_id][0].key, item.season, absent)
            )
    return RemovalPlan(
        files=tuple(planned.values()),
        missing=missing,
        targets=tuple(targets),
        shared=frozenset(_plain(path) for path in own if _file(path) in shared),
        used_elsewhere=frozenset(
            _plain(path) for path in own if _file(path) in elsewhere | (taken - shared)
        ),
        protected=frozenset(protected),
    )


def engine_targets(engine: Engine, items: Sequence[RemovalItem]) -> tuple[EngineTarget, ...]:
    """What the engine holds of *items*, their files gone already."""
    held, _, _ = _engine_files(engine, items)
    return tuple(
        EngineTarget(item.media_id, held[item.media_id][0].key, item.season, ())
        for item in items
        if item.media_id in held
    )


def forget_gone(engine: Engine, target: EngineTarget, gone: Collection[str]) -> None:
    """Have the engine evict *target* and forget its files *gone*, those off the disk. Any other
    file of it, such as one imported meanwhile, stays and stays on its record.

    Raises:
        EngineError: when the engine cannot be asked, or did not do it.
    """
    really = {_file(path) for path in gone}
    held = [f.path for f in engine.files_of(target.key, target.season)]
    forget = {
        path
        for path in held
        if (path in target.absent or _file(path) in really) and not os.path.lexists(path)
    }
    engine.forget_files(target.key, target.season, forget)


def came_meanwhile(
    engine: Engine, plan: RemovalPlan, target: EngineTarget, gone: Collection[str]
) -> list[str]:
    """The files of *target* on disk that the plan did not name, or that took the place of one
    *gone*: they stay."""
    known = {_file(f.path) for f in plan.files} | {_file(path) for path in plan.stays}
    known -= {_file(path) for path in gone}
    return [
        f.path
        for f in engine.files_of(target.key, target.season)
        if os.path.lexists(f.path) and _file(f.path) not in known
    ]


def came_text(title: str | None, came: Sequence[str]) -> str:
    """What History says of the files that *came_meanwhile*."""
    files = "1 file" if len(came) == 1 else f"{len(came)} files"
    return (
        f"Not deleted: {title} — {files} came while the rest was deleted, and "
        f"{'stays' if len(came) == 1 else 'stay'} ({os.path.basename(came[0])})"
    )
