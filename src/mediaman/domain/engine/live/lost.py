"""Files the engine holds that are gone from a disk that is connected.

Only a person's press has one let go: the disk is looked at afresh, and whatever it cannot say
for certain leaves the record as it is.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
from collections.abc import Collection, Mapping
from enum import StrEnum

from mediaman.domain.engine.api import EpisodeRef, MediaFile, TitleKey
from mediaman.domain.engine.library import on_disk, presence, store, wanted
from mediaman.domain.engine.live import reads
from mediaman.domain.library.scanner.repository import fetch_unbooked_media_ids


class Kept(StrEnum):
    """Why nothing was let go."""

    #: The engine holds no file of it any more: another press was first.
    ASKED = "asked"
    THERE = "there"
    #: The disk of its library folder is not connected.
    AWAY = "away"
    #: Its disk gave no answer in time, or cannot be read.
    SILENT = "silent"
    #: Something of it is being put in place, replaced or deleted.
    BUSY = "busy"


def let_go(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef] = ()
) -> frozenset[EpisodeRef | None] | Kept:
    """Hold no longer the film's file, or those of *episodes*, that are truly gone: the episodes
    let go of (None for the film), which nobody wants until they are asked for, or why none was."""
    files = _files(conn, key, episodes)
    title = conn.execute(
        "SELECT t.id, r.path FROM "
        f"{'engine_movies' if key.kind == 'movie' else 'engine_series'} t"  # nosec B608
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.tmdb_id = ? AND t.path IS NOT NULL",
        (key.tmdb_id,),
    ).fetchone()
    if not files or title is None:
        return Kept.ASKED
    paths = [f.path for f in files.values()]
    seen = on_disk.look_at_all(
        [title["path"]], lambda root: _look(root, paths), on_disk.SAVE_SECONDS
    ).get(title["path"])
    if seen is None:
        return Kept.SILENT
    root, gone = seen
    if presence.is_away(conn, title["path"], root):
        return Kept.AWAY
    if None in gone.values():
        return Kept.SILENT
    # What moved while the disk was read is not what was looked for.
    lost = {i: f for i, f in _files(conn, key, episodes).items() if gone.get(f.path)}
    if not lost:
        return Kept.ASKED if any(gone.values()) else Kept.THERE
    if _is_busy(conn, key, title["id"], lost):
        return Kept.BUSY
    kind = "movie" if key.kind == "movie" else "episode"
    freed: set[EpisodeRef | None] = set()
    for file_id, file in lost.items():
        if kind == "episode":
            store.note_deleted(conn, file_id)
        # Of two presses at once, one lets go of it.
        if wanted.file_vanished(conn, kind, file_id):
            freed |= set(file.episodes) or {None}
        with contextlib.suppress(ValueError):  # an import still names it
            store.remove_file(conn, kind, file_id)
    return frozenset(freed) or Kept.ASKED


def _files(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]
) -> dict[int, MediaFile]:
    found = reads.files_by_id(conn, key)
    if key.kind == "movie":
        return found
    return {i: f for i, f in found.items() if set(f.episodes) & set(episodes)}


def _look(root: str, paths: Collection[str]) -> tuple[presence.Look, dict[str, bool | None]]:
    gone = {path: _is_gone(path) for path in paths}
    # Last, so that a disk that went away meanwhile is seen to have.
    return presence.look(root), gone


def _is_gone(path: str) -> bool | None:
    """Whether the file is not there; None where that cannot be told."""
    try:
        os.stat(path)
        return False
    except FileNotFoundError:
        # What is left of the way to it must be a folder that can be read: a link may lead to
        # a disk that is away.
        near = path
        while not os.path.lexists(near):
            near = os.path.dirname(near)
        try:
            os.listdir(near)
        except OSError:
            return None
        return True
    except OSError:
        return None


def _is_busy(
    conn: sqlite3.Connection, key: TitleKey, title_id: int, files: Mapping[int, MediaFile]
) -> bool:
    """Whether a download of the title is being put in place, one is under way for any of
    *files*, or mediaman deletes one of them or may put it back."""
    grabs = conn.execute(
        "SELECT g.state, e.file_id FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id WHERE g.kind = ? AND g.title_id = ?",
        (key.kind, title_id),
    ).fetchall()
    if any(
        key.kind == "movie" or g["state"] in ("completed", "importing") or g["file_id"] in files
        for g in grabs
    ):
        return True
    going = {path for (path,) in conn.execute("SELECT original FROM title_swap_links")}
    for media_id in fetch_unbooked_media_ids(conn):
        for (path,) in conn.execute("SELECT file_path FROM media_items WHERE id = ?", (media_id,)):
            going.add(path or "")
    return any(
        f.path == path or f.path.startswith(path.rstrip("/") + "/")
        for f in files.values()
        for path in going
        if path
    )
