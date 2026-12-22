"""What a delete removes, worked out once before anything goes: a person's, the evictor's and the
scheduled pass's alike.

``plan_removal`` reads the library, the download engine's record and the disk, and names each file
that goes, with its size. Only a title's own files go: those Plex lists for it, and those the
engine recorded for the title with its ids. A folder alone makes no file a title's.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from mediaman.domain.engine.api import Engine, MediaFile, Title, TitleKey
from mediaman.domain.library.scanner.repository.scheduled_actions import fetch_others_paths
from mediaman.platform.storage import (
    file_stamp,
    path_on_delete_root_device,
    path_within_delete_roots,
    unavailable_folder,
)


class RemovalRefused(Exception):
    """Nothing may be removed, for *media_id*; the message says why, to follow "Not deleted: "."""

    def __init__(self, media_id: str, why: str) -> None:
        super().__init__(why)
        self.media_id = media_id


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


class PlannedFile(NamedTuple):
    """A file on disk that goes with the item *media_id*, its sidecars with it."""

    media_id: str
    path: str
    size_bytes: int
    stamp: list[int]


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
    #: Files of the items that another library item lists too, so they stay.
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


def _real(path: str) -> str:
    """*path* with the links of its folder followed: two spellings of one file give one path."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def why_not_deletable(path: str, allowed_roots: list[str]) -> str | None:
    """Why ``delete_tracked_files`` would refuse or fail to remove *path*, or None when it
    would not. Read before anything is removed or forgotten, so a title is never left half gone.
    """
    if not path_within_delete_roots(path, allowed_roots):
        return f"{path} is not inside a delete folder"
    if os.path.islink(path):
        return f"{path} is a symlink"
    if os.path.lexists(path) and not os.path.isfile(path):
        return f"{path} is not a regular file"
    if not path_on_delete_root_device(path, allowed_roots):
        return f"{path} is on another disk than its delete folder"
    folder = os.path.dirname(path)
    if os.path.lexists(path) and not os.access(folder, os.W_OK | os.X_OK):
        return f"mediaman cannot remove files in {folder}: it is not allowed to write there"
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
    return not {_real(f.path) for f in recorded}.isdisjoint(map(_real, item.paths))


def _engine_files(
    engine: Engine, items: Sequence[RemovalItem]
) -> tuple[dict[str, tuple[TitleKey, tuple[MediaFile, ...]]], set[str]]:
    """What the engine holds of each item, by its id, and which of those files (their real
    paths) also hold an episode of a season not among *items*.

    A title is an item's only when its folder holds a file Plex lists: one found by its id
    alone is another copy, elsewhere, which stays as it is.
    """
    found: dict[str, tuple[TitleKey, tuple[MediaFile, ...]]] = {}
    seasons: dict[TitleKey, set[int | None]] = {}
    whole: dict[TitleKey, tuple[MediaFile, ...]] = {}
    for item in items:
        title = engine.title_for(
            "movie" if item.movie else "tv",
            tmdb_id=item.tmdb_id,
            tvdb_id=item.tvdb_id,
            path=item.paths[0] if item.paths else None,
        )
        if title is None or not title.folder:
            continue
        folder = os.path.realpath(title.folder)
        if not any(_real(path).startswith(folder.rstrip(os.sep) + os.sep) for path in item.paths):
            continue
        recorded = whole.setdefault(title.key, engine.files_of(title.key))
        if not _is_title(item, title, recorded):
            continue
        try:
            files = engine.files_of(title.key, item.season)
        except ValueError:
            # A season the engine does not have: there is nothing of it to forget.
            continue
        found[item.media_id] = title.key, files
        seasons.setdefault(title.key, set()).add(item.season)
    shared = {
        _real(f.path)
        for key, closing in seasons.items()
        if key.kind == "tv"
        for f in whole[key]
        if any(episode.season not in closing for episode in f.episodes)
    }
    return found, shared


def _planned(media_id: str, path: str) -> PlannedFile | None:
    try:
        stamp = file_stamp(path)
        if stamp is None:
            return None
        return PlannedFile(media_id, _plain(path), os.lstat(path).st_size, stamp)
    except OSError as exc:
        raise RemovalRefused(media_id, f"{path} could not be read ({exc})") from exc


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
    held, shared = _engine_files(engine, items)
    gone = {_real(path) for path in removed}
    listed = {item.media_id: {_real(p): p for p in item.paths} for item in items}
    recorded = {
        item.media_id: {_real(f.path): f.path for f in held[item.media_id][1]}
        if item.media_id in held
        else {}
        for item in items
    }
    own = [path for one in (listed, recorded) for files in one.values() for path in files.values()]
    names = {os.path.basename(path) for path in own}
    folders = {os.path.dirname(path) for path in own}
    ours = {real for files in recorded.values() for real in files}
    # Resolving a path reads the disk, so only those that may be one of these files are.
    others = [
        path
        for path in engine.imported_at()
        if os.path.basename(path) in names or os.path.dirname(path) in folders
    ]
    of_other_titles = {path for path in others if _real(path) not in ours}
    of_other_items = fetch_others_paths(conn, own, [item.media_id for item in items])
    taken = {_real(path) for path in of_other_titles}
    elsewhere = {_real(path) for path in own}.intersection(
        _real(path) for path in of_other_items if os.path.basename(path) in names
    )
    protected = of_other_titles | of_other_items | {p for p in own if _real(p) in shared}

    planned: dict[str, PlannedFile] = {}
    missing: dict[str, tuple[str, ...]] = {}
    targets = []
    for item in items:
        mine, engines = listed[item.media_id], recorded[item.media_id]
        if theirs := [path for real, path in mine.items() if real in taken - shared]:
            raise RemovalRefused(
                item.media_id,
                f"the download engine has {os.path.basename(theirs[0])} on record for another "
                "title, or is replacing it just now",
            )
        if mine and mine.keys() <= shared:
            raise RemovalRefused(
                item.media_id, "every file of it also holds episodes of another season, which stays"
            )
        if mine and mine.keys() <= shared | elsewhere:
            raise RemovalRefused(item.media_id, "another title uses its files, so they stay")
        lost: dict[str, str] = {}
        extra = False
        for real, path in {**engines, **mine}.items():
            if real in shared or real in elsewhere:
                continue
            if (refusal := why_not_deletable(path, allowed_roots)) is not None:
                raise RemovalRefused(item.media_id, refusal)
            file = _planned(item.media_id, path)
            if file is not None:
                planned[real] = file
                extra = extra or real not in mine
            elif real in gone:
                continue
            elif (folder := unavailable_folder(path, allowed_roots)) is not None:
                raise RemovalRefused(
                    item.media_id,
                    f"{folder} is empty or not mounted, so mediaman cannot tell what is on disk",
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
            targets.append(EngineTarget(item.media_id, held[item.media_id][0], item.season, absent))
    return RemovalPlan(
        files=tuple(planned.values()),
        missing=missing,
        targets=tuple(targets),
        shared=frozenset(_plain(path) for path in own if _real(path) in shared),
        used_elsewhere=frozenset(_plain(path) for path in own if _real(path) in elsewhere),
        protected=frozenset(protected),
    )


def engine_targets(engine: Engine, items: Sequence[RemovalItem]) -> tuple[EngineTarget, ...]:
    """What the engine holds of *items*, their files gone already."""
    held, _ = _engine_files(engine, items)
    return tuple(
        EngineTarget(item.media_id, held[item.media_id][0], item.season, ())
        for item in items
        if item.media_id in held
    )


def forget_gone(engine: Engine, target: EngineTarget, gone: Collection[str]) -> None:
    """Have the engine evict *target* and forget its files *gone*, those off the disk. Any other
    file of it, such as one imported meanwhile, stays and stays on its record.

    Raises:
        EngineError: when the engine cannot be asked, or did not do it.
    """
    really = {_real(path) for path in gone}
    held = [f.path for f in engine.files_of(target.key, target.season)]
    forget = {
        path
        for path in held
        if (path in target.absent or _real(path) in really) and not os.path.lexists(path)
    }
    engine.forget_files(target.key, target.season, forget)


def came_meanwhile(
    engine: Engine, plan: RemovalPlan, target: EngineTarget, gone: Collection[str]
) -> list[str]:
    """The files of *target* on disk that the plan did not name, or that took the place of one
    *gone*: they stay."""
    known = {_real(f.path) for f in plan.files} | {_real(path) for path in plan.stays}
    known -= {_real(path) for path in gone}
    return [
        f.path
        for f in engine.files_of(target.key, target.season)
        if os.path.lexists(f.path) and _real(f.path) not in known
    ]


def came_text(title: str | None, came: Sequence[str]) -> str:
    """What History says of the files that *came_meanwhile*."""
    files = "1 file" if len(came) == 1 else f"{len(came)} files"
    return (
        f"Not deleted: {title} — {files} came while the rest was deleted, and "
        f"{'stays' if len(came) == 1 else 'stay'} ({os.path.basename(came[0])})"
    )
