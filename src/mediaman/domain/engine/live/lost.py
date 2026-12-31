"""Files the engine holds that are gone from a disk that is connected, and those on a disk that
is away.

Only a person's press has one let go: the disk is looked at afresh, and whatever it cannot say
for certain leaves the record as it is. A file on a disk that is away is parted from its title
instead, where another disk can take a new copy, and comes back with its disk.
"""

from __future__ import annotations

import contextlib
import os
import posixpath
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping
from enum import Enum, StrEnum, auto
from typing import NamedTuple

from mediaman.domain.disks import claims
from mediaman.domain.engine import placing, state
from mediaman.domain.engine.api import EpisodeRef, MediaFile, TitleKey
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.select import VIDEO_EXTENSIONS
from mediaman.domain.engine.library import on_disk, parted, presence, store, wanted
from mediaman.domain.engine.live import reads
from mediaman.domain.library.scanner.repository import fetch_unbooked_media_ids
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso


class Kept(StrEnum):
    """Why nothing was let go."""

    #: The disk of its library folder is not connected.
    AWAY = "away"
    #: Its disk gave no answer in time, or cannot be read.
    SILENT = "silent"
    #: Something of it is being put in place, replaced or deleted.
    BUSY = "busy"
    #: It was forbidden while the disk was looked at.
    FORBIDDEN = "forbidden"


#: Episodes; None stands for a film.
_Refs = frozenset[EpisodeRef | None]


class Looked(NamedTuple):
    """What a look at the files found. With nothing in any, the engine holds none of them any
    more."""

    #: Let go of: nobody wants them until they are asked for.
    gone: _Refs = frozenset()
    #: Their files are there, or play already.
    back: _Refs = frozenset()
    #: A video that may be theirs is there under another name.
    renamed: _Refs = frozenset()


#: How long a page waits for a disk.
_PAGE_SECONDS = 2.0


class _At(Enum):
    THERE = auto()
    GONE = auto()
    RENAMED = auto()
    UNKNOWN = auto()


def let_go(
    conn: sqlite3.Connection,
    key: TitleKey,
    episodes: Collection[EpisodeRef] = (),
    playable: Collection[EpisodeRef] = (),
    forbidden: Callable[[], bool] = lambda: False,
) -> Looked | Kept:
    """Hold no longer the film's file, or those of *episodes*, that are truly gone. A file with
    any of the *playable* episodes stays. *forbidden* is asked once nothing is waited for any
    more, as the look may take seconds."""
    files = _files(conn, key, episodes)
    stay = {i for i, f in files.items() if set(f.episodes) & set(playable)}
    back = _refs(files.pop(i) for i in stay)
    title = _title(conn, key)
    if not files or title is None:
        return Looked(back=back)
    found, unsaid = _find(conn, key, title, files, on_disk.SAVE_SECONDS)
    if _At.UNKNOWN in found.values():
        return Kept.SILENT
    if unsaid and _At.GONE not in found.values():
        return unsaid
    # What moved while the disk was read is not what was looked for.
    files = {i: f for i, f in _files(conn, key, episodes).items() if i not in stay}
    lost = {i: f for i, f in files.items() if found.get(f.path) is _At.GONE}
    back |= _refs(f for f in files.values() if found.get(f.path) is _At.THERE)
    renamed = _refs(f for f in files.values() if found.get(f.path) is _At.RENAMED)
    if lost and _is_busy(conn, key, title["id"], lost):
        return Kept.BUSY
    if lost and forbidden():
        return Kept.FORBIDDEN
    kind = "movie" if key.kind == "movie" else "episode"
    freed: _Refs = frozenset()
    for file_id, file in lost.items():
        if kind == "episode":
            store.note_deleted(conn, file_id)
        # Of two presses at once, one lets go of it.
        if wanted.file_vanished(conn, kind, file_id):
            freed |= _refs([file])
        with contextlib.suppress(ValueError):  # an import still names it
            store.remove_file(conn, kind, file_id)
    return Looked(freed, back, renamed)


def gone(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef] = ()) -> _Refs:
    """The film (None), or those of *episodes*, whose file is seen to be gone from a disk that
    can be read, as ``let_go`` would find it. Nothing is changed, and a disk that is away or
    silent says that none is."""
    files, title = _files(conn, key, episodes), _title(conn, key)
    if not files or title is None:
        return frozenset()
    found, _unsaid = _find(conn, key, title, files, _PAGE_SECONDS)
    return _refs(f for f in files.values() if found.get(f.path) is _At.GONE)


def _title(conn: sqlite3.Connection, key: TitleKey) -> sqlite3.Row | None:
    """The title's id, where it has a folder of its own in a library folder."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT t.id FROM "
        f"{'engine_movies' if key.kind == 'movie' else 'engine_series'} t"  # nosec B608
        " JOIN engine_root_folders r ON r.id = t.root_folder_id"
        " WHERE t.tmdb_id = ? AND t.path IS NOT NULL",
        (key.tmdb_id,),
    ).fetchone()
    return row


def _find(
    conn: sqlite3.Connection,
    key: TitleKey,
    title: sqlite3.Row,
    files: Mapping[int, MediaFile],
    seconds: float,
) -> tuple[dict[str, _At], Kept | None]:
    """Where each of *files*, by id, is, by path, and why one library folder they are in says
    nothing of its own, where one does."""
    places = {
        row["file_id"]: (row["root"], posixpath.join(row["root"], row["folder"]))
        for row in conn.execute(
            "SELECT file_id, root, folder FROM engine_file_places WHERE kind = ? AND title_id = ?",
            ("movie" if key.kind == "movie" else "episode", title["id"]),
        )
    }
    asked: dict[str, tuple[str, dict[str, MediaFile]]] = {}
    for file_id, file in files.items():
        root, folder = places[file_id]
        asked.setdefault(folder, (root, {}))[1][file.path] = file
    known = {f.path for f in reads.files_by_id(conn, key).values()}

    def read(folder: str) -> tuple[presence.Look, dict[str, _At]]:
        root, theirs = asked[folder]
        return _look(root, folder, theirs, known)

    seen = on_disk.look_at_all(list(asked), read, seconds)
    found: dict[str, _At] = {}
    unsaid: Kept | None = None
    for folder, (root, _theirs) in asked.items():
        answer = seen.get(folder)
        if answer is None:
            unsaid = unsaid or Kept.SILENT
        elif presence.is_away(conn, root, answer[0]):
            unsaid = unsaid or Kept.AWAY
        else:
            found |= answer[1]
    return found, unsaid


# The films and episodes whose file, the present one or else one let go of, has a place.
_PLACED = (
    "SELECT {numbers}, {title}.tmdb_id AS tmdb, p.root, d.plex_sees, d.state FROM {tables}"
    " LEFT JOIN engine_parted_files x ON s.file_id IS NULL AND x.kind = '{kind}'"
    " AND x.slot_id = s.id"
    " JOIN engine_file_places p ON p.kind = '{kind}' AND p.file_id = COALESCE(s.file_id, x.file_id)"
    " JOIN engine_root_folders r ON r.id = p.root_folder_id"
    " LEFT JOIN engine_disks d ON d.id = r.disk_id"
)
_ALL_PLACED = {
    "movie": _PLACED.format(
        numbers="NULL AS season, NULL AS number",
        tables="engine_movies s",
        kind="movie",
        title="s",
    ),
    "tv": _PLACED.format(
        numbers="s.season_number AS season, s.episode_number AS number",
        tables="engine_series t JOIN engine_episodes s ON s.series_id = t.id",
        kind="episode",
        title="t",
    ),
}
_AWAY = {
    "movie": _ALL_PLACED["movie"] + " WHERE s.tmdb_id = ?",
    "tv": _ALL_PLACED["tv"] + " WHERE t.tmdb_id = ?",
}


def away(conn: sqlite3.Connection, key: TitleKey) -> _Refs:
    """The film (None) or the episodes that cannot be played as their file is on a disk that is
    away, those let go of to be got again among them. None of a disk Plex still reads."""
    rows = conn.execute(_AWAY[key.kind], (key.tmdb_id,)).fetchall()
    # A disk that counts as gone holds nothing any more, and one only waking is not away.
    rows = [r for r in rows if r["state"] != "gone" and r["plex_sees"] != 1]
    folders = set(presence.disconnected(conn, {r["root"] for r in rows})) if rows else set()
    return frozenset(
        None if r["season"] is None else EpisodeRef(r["season"], r["number"])
        for r in rows
        if r["root"] in folders
    )


def away_titles(conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The titles, as (``movie`` or ``tv``, TMDB id), of which nothing can be played as their
    disk is away. Reads each folder that has a file once, however many titles there are."""
    rows = [(kind, r) for kind, sql in _ALL_PLACED.items() for r in conn.execute(sql)]
    roots = {r["root"] for _, r in rows if r["state"] != "gone" and r["plex_sees"] != 1}
    folders = set(presence.disconnected(conn, roots)) if roots else set()
    found: dict[tuple[str, int], bool] = {}
    for kind, row in rows:
        if row["state"] != "gone":
            gone = row["plex_sees"] != 1 and row["root"] in folders
            found[kind, row["tmdb"]] = gone and found.get((kind, row["tmdb"]), True)
    return {key for key, every in found.items() if every}


def stalled(conn: sqlite3.Connection, key: TitleKey) -> dict[int, _Refs]:
    """The downloads not yet in that are on their way to a disk that is away, by id, with the
    film (None) or the episodes each is for."""
    title = _title_id(conn, key)
    rows = conn.execute(
        "SELECT g.id, e.season_number, e.episode_number, p.root, d.plex_sees FROM engine_grabs g"  # nosec B608
        " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
        " JOIN engine_grab_places p ON p.grab_id = g.id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id"
        " LEFT JOIN engine_disks d ON d.id = r.disk_id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        f" WHERE g.kind = ? AND g.title_id = ? AND {state.UNFINISHED_SQL}",
        (key.kind, title),
    ).fetchall()
    rows = [r for r in rows if r["plex_sees"] != 1]
    folders = set(presence.disconnected(conn, {r["root"] for r in rows})) if rows else set()
    found: dict[int, set[EpisodeRef | None]] = {}
    for r in rows:
        if r["root"] in folders:
            episode = r["season_number"]
            ref = None if episode is None else EpisodeRef(episode, r["episode_number"])
            found.setdefault(r["id"], set()).add(ref)
    return {grab: frozenset(refs) for grab, refs in found.items()}


def only_stalled(conn: sqlite3.Connection, key: TitleKey, season: int | None = None) -> bool:
    """Whether the film, or the season, has downloads under way and each is on its way to a disk
    that is away."""
    title = _title_id(conn, key)
    under_way = {
        row[0]
        for row in conn.execute(
            "SELECT g.id FROM engine_grabs g"
            " JOIN engine_grab_items i ON i.grab_id = g.id AND i.active = 1"
            " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE g.kind = ? AND g.title_id = ? AND (? IS NULL OR e.season_number = ?)",
            (key.kind, title, season, season),
        )
    }
    return bool(under_way) and under_way <= stalled(conn, key).keys()


def drop_stalled(conn: sqlite3.Connection, key: TitleKey, refs: _Refs) -> None:
    """Cancel each download of any of *refs* that is on its way to a disk that is away, so that
    it is searched for anew. Outside any open transaction."""
    for grab, of in stalled(conn, key).items():
        if of & refs:
            state.cancel_for_missing_disk(conn, grab, now_iso(), error=state.ELSEWHERE)


def has_other_disk(conn: sqlite3.Connection, key: TitleKey, season: int | None) -> bool:
    """Whether a disk that is there can take a new copy of the film or the season."""
    title = _title_id(conn, key)
    return title is not None and bool(placing.shared_roots(conn, Unit(key.kind, title, season)))


def let_go_away(
    conn: sqlite3.Connection, key: TitleKey, refs: Collection[EpisodeRef | None]
) -> Kept | None:
    """Part the film, or each of the episodes *refs*, from its file, which is on a disk that is
    away; why nothing was parted, where nothing was."""
    title = _title_id(conn, key)
    if title is None:
        return None
    episodes = [r for r in refs if r is not None]
    season = episodes[0].season if episodes else None
    with write_transaction(conn):
        if claims.held(conn, key.kind, title, season, grabbing=True):
            return Kept.BUSY
        if key.kind == "movie":
            parted.part(conn, "movie", [title])
        else:
            parted.part(conn, "episode", _episode_ids(conn, title, episodes))
    return None


def is_stopped(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef] = ()
) -> bool:
    """Whether a person stopped other copies of the film, or of any of *episodes*, or switched
    it off, and nobody has wanted it again since."""
    title = _title_id(conn, key)
    return title is not None and wanted.copies_stopped(
        conn, key.kind, title, _episode_ids(conn, title, episodes)
    )


def is_evicted(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]) -> bool:
    """Whether the season of any of *episodes* was evicted."""
    title = _title_id(conn, key)
    return title is not None and store.is_evicted(
        conn, episode_ids=_episode_ids(conn, title, episodes)
    )


def has_any(conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]) -> bool:
    """Whether the show has any of *episodes*."""
    title = _title_id(conn, key)
    return title is not None and bool(_episode_ids(conn, title, episodes))


def _title_id(conn: sqlite3.Connection, key: TitleKey) -> int | None:
    table = "engine_movies" if key.kind == "movie" else "engine_series"
    row = conn.execute(
        f"SELECT id FROM {table} WHERE tmdb_id = ?",  # nosec B608
        (key.tmdb_id,),
    ).fetchone()
    return None if row is None else int(row[0])


def _episode_ids(
    conn: sqlite3.Connection, series_id: int, episodes: Collection[EpisodeRef]
) -> list[int]:
    if not episodes:
        return []
    return [
        row["id"]
        for row in store.list_episodes(conn, series_id)
        if EpisodeRef(row["season_number"], row["episode_number"]) in episodes
    ]


def _refs(files: Iterable[MediaFile]) -> _Refs:
    return frozenset(e for f in files for e in (f.episodes or (None,)))


def _files(
    conn: sqlite3.Connection, key: TitleKey, episodes: Collection[EpisodeRef]
) -> dict[int, MediaFile]:
    found = reads.files_by_id(conn, key)
    if key.kind == "movie":
        return found
    return {i: f for i, f in found.items() if set(f.episodes) & set(episodes)}


# --- On the disk, where every read may hang or fail ---


def _look(
    root: str, folder: str, files: Mapping[str, MediaFile], known: Collection[str]
) -> tuple[presence.Look, dict[str, _At]]:
    """Where *files*, by path, of the title in *folder* are, which records those *known*. A disk
    that fails reads as away; OSError where a renamed file cannot be looked for."""
    found = {path: _at(path, root, folder) for path in files}
    if _At.GONE in found.values():
        strays = _unrecorded(folder, known)
        for path, file in files.items():
            if found[path] is _At.GONE and any(_may_be(file, *stray) for stray in strays):
                found[path] = _At.RENAMED
    # Last, so that a disk that went away meanwhile is seen to have.
    return presence.look(root), found


def _may_be(file: MediaFile, path: str, size: int) -> bool:
    """Whether the video at *path* may be the lost *file*: renamed, it has its size, of which 0 is
    one nobody knows, and converted to another container its place and name."""
    converted = os.path.splitext(path)[0] == os.path.splitext(file.path)[0]
    return converted or file.size_bytes in (size, 0)


def _at(path: str, root: str, folder: str) -> _At:
    try:
        os.stat(path)
        return _At.THERE
    except FileNotFoundError:
        return _At.GONE if _can_tell(path, root, folder) else _At.UNKNOWN
    except OSError:
        return _At.UNKNOWN


def _can_tell(path: str, root: str, folder: str) -> bool:
    """Whether the way to a file not found says that it is gone, and not that a disk is away."""
    # A link leads to another disk, whose mount point stays when it is gone.
    if not os.path.realpath(path).startswith(os.path.realpath(root).rstrip("/") + "/"):
        return False
    # So may a folder between the library and the title be such a mount point: neither its age
    # nor what else is in it tells one from a folder whose last title was deleted.
    between = os.path.dirname(folder)
    while len(between) > len(root):
        if not presence.look(between).holds:
            return False
        between = os.path.dirname(between)
    near = path
    while not os.path.lexists(near):
        near = os.path.dirname(near)
    try:
        os.listdir(near)
    except OSError:
        return False
    return True


def _unrecorded(folder: str, known: Collection[str]) -> list[tuple[str, int]]:
    """The videos in the title's folder that the engine has no record of, with their sizes."""

    def failed(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            raise exc

    found = []
    for at, _below, names in os.walk(folder, onerror=failed):
        for name in names:
            path = os.path.join(at, name)
            if os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS and path not in known:
                with contextlib.suppress(FileNotFoundError):  # a link that leads nowhere
                    found.append((path, os.stat(path).st_size))
    return found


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
