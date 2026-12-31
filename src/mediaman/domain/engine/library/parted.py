"""Files a film or episode let go of, and what becomes of them when their disk is back.

A film or episode is parted from its file when it is got again elsewhere or its disk counts as
gone; the file's row stays and says which disk it is on. Where the disk returns and the slot has no
other file, the old one is taken back. Where there is another by now, one of the two is deleted.

A file that could not leave a disk that is being emptied is ``LEFT`` there: it goes once its title
has another and it can be deleted, and is taken back only where the disk is used on after all.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import posixpath
import sqlite3
from collections.abc import Collection
from datetime import datetime
from functools import partial
from typing import NamedTuple

from mediaman.domain.disks import claims, clock, trash
from mediaman.domain.engine.api import TitleKey, UnknownTitle
from mediaman.domain.engine.decide.profiles import file_standing
from mediaman.domain.engine.library import plex_paths, store
from mediaman.domain.engine.search import context
from mediaman.domain.eviction.playing import playing_now, plex_sessions
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.platform.db import write_transaction
from mediaman.platform.storage._delete_roots import DeletionRefused
from mediaman.platform.storage.deletion import delete_tracked_files
from mediaman.platform.storage.path_safety import configured_delete_roots
from mediaman.shared.evicted import GONE_DETAIL
from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

# What a parted row's kind names: the slot table, what says which title and season, its files.
_SLOTS = {
    "movie": (
        "engine_movies",
        "id AS title, NULL AS season, file_id",
        "engine_movie_files",
    ),
    "episode": (
        "engine_episodes",
        "series_id AS title, season_number AS season, file_id",
        "engine_episode_files",
    ),
}
# The ``engine_meta`` key, before the table and this of a row in it, of whether it was wanted when
# its disk began to count as gone.
_WANTED = "parted:wanted:"
_WANTED_BY = {
    "engine_movies": "id",
    "engine_episodes": "id",
    "engine_seasons": "series_id || ':' || season_number",
    "engine_series": "id",
}
#: Why a title has let go of what an emptying left behind, which could not be deleted or not be
#: read; else ``again`` or ``gone``.
LEFT = "left"
UNREAD = "unread"
_OF_SEASON = "series_id = ? AND season_number = ?"
_GRAB_COLUMN = {"movie": "movie_id", "episode": "episode_id"}


def part(
    conn: sqlite3.Connection,
    kind: str,
    slots: Collection[int],
    why: str = "again",
    *,
    evicted_at: str | None = None,
) -> None:
    """Have each film or episode of *slots* let go of its file, and remember which it was. Of a
    disk that is *gone*, and of what cannot be read, also whether it was wanted; episodes are then
    of one season, which given *evicted_at* leaves whole."""
    table = _SLOTS[kind][0]
    with write_transaction(conn):
        if why in ("gone", UNREAD):
            one = _slot(conn, kind, next(iter(slots))) if slots else None
            if kind == "movie":
                for slot in slots:
                    _note_wanted(conn, table, "id = ?", (slot,))
            elif one is not None:
                # What misses something already may be on for that alone.
                known = _misses(conn, one["title"])
                show = (one["title"],)
                _note_wanted(conn, "engine_series", "id = ?", show, known=known)
                _note_wanted(conn, "engine_seasons", "series_id = ?", show, known=known)
                of_season = (one["title"], one["season"])
                known = _misses(conn, *of_season)
                _note_wanted(conn, "engine_episodes", _OF_SEASON, of_season, known=known)
        for slot in slots:
            row = conn.execute(f"SELECT file_id FROM {table} WHERE id = ?", (slot,)).fetchone()  # nosec B608
            if row is None or row["file_id"] is None:
                continue
            _remember(conn, kind, slot, row["file_id"], why, evicted_at)
            conn.execute(f"UPDATE {table} SET file_id = NULL WHERE id = ?", (slot,))  # nosec B608


def _note_wanted(
    conn: sqlite3.Connection,
    table: str,
    where: str,
    params: tuple[int, ...],
    *,
    known: bool = False,
) -> None:
    """Note whether each was wanted; where that is *known* already, only of those not noted."""
    conn.execute(
        f"INSERT OR {'IGNORE' if known else 'REPLACE'} INTO engine_meta (key, value)"  # nosec B608
        f" SELECT '{_WANTED}{table}:' || {_WANTED_BY[table]}, monitored FROM {table} WHERE {where}",
        params,
    )


def _as_it_left(conn: sqlite3.Connection, table: str, where: str, params: tuple[int, ...]) -> None:
    """Have what came back be wanted as it was when it left, once; as it is where that is not
    known."""
    key = f"'{_WANTED}{table}:' || {_WANTED_BY[table]}"
    conn.execute(
        f"UPDATE {table} SET monitored = CAST(COALESCE("  # nosec B608
        f"(SELECT value FROM engine_meta WHERE key = {key}), monitored) AS INTEGER) WHERE {where}",
        params,
    )
    conn.execute(
        f"DELETE FROM engine_meta WHERE key IN (SELECT {key} FROM {table} WHERE {where})",  # nosec B608
        params,
    )


def _misses(conn: sqlite3.Connection, series_id: int, season: int | None = None) -> bool:
    """Whether an episode of the show, or of the season, has let go of its file and got no other."""
    found = conn.execute(
        "SELECT 1 FROM engine_parted_files p JOIN engine_episodes e ON e.id = p.slot_id"
        " WHERE p.kind = 'episode' AND e.file_id IS NULL AND e.series_id = ?"
        " AND (? IS NULL OR e.season_number = ?)",
        (series_id, season, season),
    )
    return found.fetchone() is not None


def _slot_as_it_left(conn: sqlite3.Connection, kind: str, slot: sqlite3.Row, slot_id: int) -> None:
    """``_as_it_left`` for a film or an episode that has a file again, and for its season and its
    show once they miss nothing more."""
    _as_it_left(conn, _SLOTS[kind][0], "id = ?", (slot_id,))
    if kind == "episode" and not _misses(conn, slot["title"], slot["season"]):
        season_as_it_left(conn, slot["title"], slot["season"])
        if not _misses(conn, slot["title"]):
            _as_it_left(conn, "engine_series", "id = ?", (slot["title"],))
            _as_it_left(conn, "engine_seasons", "series_id = ?", (slot["title"],))


def season_as_it_left(conn: sqlite3.Connection, series_id: int, season: int) -> None:
    """Have the season and its episodes be wanted as they were when their disk was gone."""
    with write_transaction(conn):
        for table in ("engine_seasons", "engine_episodes"):
            _as_it_left(conn, table, _OF_SEASON, (series_id, season))


def remember_copy(
    conn: sqlite3.Connection, kind: str, file_id: int, root_id: int, why: str = "gone"
) -> None:
    """Have the films or episodes of the file remember that the same file may also lie in the
    library folder *root_id*, on a disk that counts as gone or was emptied."""
    table, _, files = _SLOTS[kind]
    with write_transaction(conn):
        row = conn.execute(f"SELECT * FROM {files} WHERE id = ?", (file_id,)).fetchone()  # nosec B608
        if row is None:
            return
        copy = dict(row) | {"id": None, "root_folder_id": root_id, "imported_from_grab_id": None}
        copy_id = conn.execute(
            f"INSERT INTO {files} ({', '.join(copy)}) VALUES ({', '.join('?' * len(copy))})",  # nosec B608
            tuple(copy.values()),
        ).lastrowid
        assert copy_id is not None
        for slot in conn.execute(
            f"SELECT id FROM {table} WHERE file_id = ?",  # nosec B608
            (file_id,),
        ).fetchall():
            _remember(conn, kind, slot["id"], copy_id, why)


def _remember(
    conn: sqlite3.Connection,
    kind: str,
    slot: int,
    file_id: int,
    why: str,
    evicted_at: str | None = None,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO engine_parted_files"
        " (kind, slot_id, file_id, parted_at, why, evicted_at) VALUES (?, ?, ?, ?, ?, ?)",
        (kind, slot, file_id, now_iso(), why, evicted_at),
    )


def _forget(conn: sqlite3.Connection, kind: str, file_id: int, slot: int | None = None) -> None:
    conn.execute(
        "DELETE FROM engine_parted_files WHERE kind = ? AND file_id = ?"
        " AND (? IS NULL OR slot_id = ?)",
        (kind, file_id, slot, slot),
    )


def _slot(conn: sqlite3.Connection, kind: str, slot: int) -> sqlite3.Row | None:
    table, columns, _ = _SLOTS[kind]
    row: sqlite3.Row | None = conn.execute(
        f"SELECT {columns} FROM {table} WHERE id = ?",
        (slot,),  # nosec B608
    ).fetchone()
    return row


def _downloading(conn: sqlite3.Connection, kind: str, slot: int) -> bool:
    found = conn.execute(
        f"SELECT 1 FROM engine_grab_items WHERE active = 1 AND {_GRAB_COLUMN[kind]} = ?",  # nosec B608
        (slot,),
    ).fetchone()
    return found is not None


def _is_there(path: str) -> bool | None:
    """Whether the file is there; None where the disk would not say."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True


def rejoin(conn: sqlite3.Connection, disk_id: int) -> None:
    """Give each film and episode that has no other file the one on this disk, which is there,
    back. A slot a download is on its way for is left until that has ended."""
    rows = conn.execute(
        "SELECT p.kind, p.slot_id, p.file_id, p.evicted_at, f.path,"
        " p.why = ? AND d.state = 'emptying' AS stays, (SELECT MAX(o.evicted_at)"
        " FROM engine_parted_files o WHERE o.kind = p.kind AND o.slot_id = p.slot_id) AS left_at"
        " FROM engine_parted_files p"
        " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
        " JOIN engine_root_folders r ON r.id = f.root_folder_id"
        " JOIN engine_disks d ON d.id = r.disk_id WHERE d.id = ?",
        (UNREAD, disk_id),
    ).fetchall()
    for row in rows:
        kind, slot_id, file_id = row["kind"], row["slot_id"], row["file_id"]
        slot = _slot(conn, kind, slot_id)
        if slot is None:
            with write_transaction(conn):
                _forget(conn, kind, file_id, slot_id)
            continue
        if slot["file_id"] is not None:
            # Got again before its disk was back: the title is on record, so it did not leave.
            with write_transaction(conn):
                if row["evicted_at"] is not None:
                    _came_back(conn, kind, slot)
                else:
                    _slot_as_it_left(conn, kind, slot, slot_id)
            continue
        if row["stays"] or _downloading(conn, kind, slot_id):
            continue
        there = None if row["path"] is None else _is_there(row["path"])
        if there is None:
            continue
        with write_transaction(conn):
            slot = _slot(conn, kind, slot_id)
            if slot is None or slot["file_id"] is not None or _downloading(conn, kind, slot_id):
                continue
            _forget(conn, kind, file_id, slot_id)
            if there:
                conn.execute(
                    f"UPDATE {_SLOTS[kind][0]} SET file_id = ? WHERE id = ?",  # nosec B608
                    (file_id, slot_id),
                )
                # A title may have left with the disk of its other copy.
                if row["left_at"] is None:
                    _slot_as_it_left(conn, kind, slot, slot_id)
                elif _unmark(conn, kind, slot, row["left_at"]) and kind == "episode":
                    season_as_it_left(conn, slot["title"], slot["season"])
            else:
                with contextlib.suppress(ValueError):  # an import still names it
                    store.remove_file(conn, kind, file_id)


def _came_back(conn: sqlite3.Connection, kind: str, slot: sqlite3.Row) -> None:
    """Have the history line of the title leaving with its disk count as no eviction any more."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    conn.execute(
        "DELETE FROM deleted_media WHERE audit_id IN"
        " (SELECT a.id FROM audit_log a JOIN deleted_media d ON d.audit_id = a.id"
        f" JOIN {table} t ON t.tmdb_id = d.tmdb_id WHERE t.id = ?"  # nosec B608
        " AND (d.media_type = 'movie') = ? AND d.season_number IS ?"
        " AND a.action = 'evicted' AND a.detail = ?)",
        (slot["title"], kind == "movie", slot["season"], GONE_DETAIL),
    )


def _unmark(conn: sqlite3.Connection, kind: str, slot: sqlite3.Row, evicted_at: str) -> bool:
    """Take back what made the title one that left with its disk; whether it still was one. A
    film is then wanted as it was; of a season nothing is, until ``season_as_it_left``."""
    _came_back(conn, kind, slot)
    title, season = slot["title"], slot["season"]
    if kind == "episode":
        cleared = conn.execute(
            "UPDATE engine_seasons SET evicted_at = NULL"
            " WHERE series_id = ? AND season_number = ? AND evicted_at = ?",
            (title, season, evicted_at),
        )
    else:
        cleared = conn.execute(
            "UPDATE engine_movies SET evicted_at = NULL WHERE id = ? AND evicted_at = ?",
            (title, evicted_at),
        )
        if cleared.rowcount:
            _as_it_left(conn, "engine_movies", "id = ?", (title,))
    return cleared.rowcount > 0


# --- Two copies ---


class _File(NamedTuple):
    row: sqlite3.Row
    path: str | None
    disk_there: bool
    back_at: datetime | None
    #: The films or episodes it is the current file of.
    slots: frozenset[int]


def _file(conn: sqlite3.Connection, kind: str, file_id: int) -> _File | None:
    table, _, files = _SLOTS[kind]
    row = conn.execute(f"SELECT * FROM {files} WHERE id = ?", (file_id,)).fetchone()  # nosec B608
    if row is None:
        return None
    place = conn.execute(
        "SELECT f.path, d.state, d.away_since, d.back_at FROM engine_file_places f"
        " JOIN engine_root_folders r ON r.id = f.root_folder_id"
        " LEFT JOIN engine_disks d ON d.id = r.disk_id WHERE f.kind = ? AND f.file_id = ?",
        (kind, file_id),
    ).fetchone()
    if place is None:
        return None
    held = conn.execute(f"SELECT id FROM {table} WHERE file_id = ?", (file_id,))  # nosec B608
    return _File(
        row,
        place["path"],
        place["away_since"] is None and place["state"] != "gone",
        parse_iso_utc(place["back_at"]),
        frozenset(r["id"] for r in held),
    )


def settle_copies(
    conn: sqlite3.Connection, plex: PlexClient, *, now: datetime, secret_key: str
) -> None:
    """Delete one of two copies of each title whose disk has been back for a whole day, the
    worse one by the engine's ranking, or where they are equal the one that came back; and what
    an emptying left behind, as soon as it can be."""
    rows = conn.execute(
        "SELECT DISTINCT kind, file_id FROM engine_parted_files ORDER BY kind, file_id"
    ).fetchall()
    for row in rows:
        try:
            _settle(conn, plex, row["kind"], row["file_id"], now, secret_key)
        except Exception:
            logger.exception(
                "parted.copies_not_settled kind=%s file=%s", row["kind"], row["file_id"]
            )


def _settle(
    conn: sqlite3.Connection,
    plex: PlexClient,
    kind: str,
    parted_id: int,
    now: datetime,
    secret_key: str,
) -> None:
    parted_rows = conn.execute(
        "SELECT slot_id, why FROM engine_parted_files WHERE kind = ? AND file_id = ?",
        (kind, parted_id),
    ).fetchall()
    slot_ids = [r["slot_id"] for r in parted_rows]
    left = any(r["why"] in (LEFT, UNREAD) for r in parted_rows)
    slots = {s: row for s in slot_ids if (row := _slot(conn, kind, s)) is not None}
    current_ids = {slot["file_id"] for slot in slots.values()}
    if not slots or None in current_ids or parted_id in current_ids:
        return
    parted = _file(conn, kind, parted_id)
    currents = {i: _file(conn, kind, i) for i in current_ids}
    if parted is None or not all(currents.values()):
        return
    others = {i: f for i, f in currents.items() if f is not None}
    every = [parted, *others.values()]
    back = [f.back_at for f in every if f.back_at is not None]
    if not left and not (back and all(clock.may_drop_second_copy(at, now) for at in back)):
        return
    if not all(f.disk_there and f.path for f in every):
        return
    # Plex is asked nothing for the many titles of a disk that lets nothing be deleted.
    if left and not may_delete(parted.path):
        return

    title_kind = "movie" if kind == "movie" else "tv"
    title_id = next(iter(slots.values()))["title"]
    seasons = {slot["season"] for slot in slots.values()}
    if any(claims.held(conn, title_kind, title_id, season) for season in seasons):
        return
    if _watched(conn, title_kind, title_id, seasons, secret_key):
        return

    wins = (
        not left
        and _better(conn, title_kind, title_id, parted, list(others.values()), now)
        and all(f.slots <= slots.keys() for f in others.values())
    )
    if wins:
        keepers, losers = {parted_id: parted}, others
    elif parted.slots:
        return  # It is still the only file of an episode.
    else:
        keepers, losers = others, {parted_id: parted}

    shown: list[tuple[str, str]] = []
    sizes: dict[int, int] = {}
    for file_id, keeper in keepers.items():
        assert keeper.path is not None
        size = _size(keeper.path)
        # Tags written by hand change a size by little: a file a tenth short is not whole.
        if size is None or size < keeper.row["size_bytes"] * 9 // 10:
            return
        in_plex = _in_plex(conn, plex, title_kind, title_id, seasons, keeper.path)
        if in_plex is None:
            return
        shown.append(in_plex)
        sizes[file_id] = size
    if not plex.trash_stays():
        return

    with write_transaction(conn):
        if any(claims.held(conn, title_kind, title_id, season) for season in seasons):
            return
        for slot_id, slot in slots.items():
            now_there = _slot(conn, kind, slot_id)
            if now_there is None or now_there["file_id"] != slot["file_id"]:
                return
        for file_id, size in sizes.items():
            conn.execute(
                f"UPDATE {_SLOTS[kind][2]} SET size_bytes = ? WHERE id = ?",  # nosec B608
                (size, file_id),
            )
        if wins:
            _forget(conn, kind, parted_id)
            for slot_id, slot in slots.items():
                conn.execute(
                    f"UPDATE {_SLOTS[kind][0]} SET file_id = ? WHERE id = ?",  # nosec B608
                    (parted_id, slot_id),
                )
                _remember(conn, kind, slot_id, slot["file_id"], "again")

    keep = [f.path for f in keepers.values() if f.path]
    section, key = shown[0]
    for file_id, loser in losers.items():
        assert loser.path is not None
        if not _delete(conn, loser.path, keep):
            continue
        with write_transaction(conn):
            _forget(conn, kind, file_id)
            store.remove_file(conn, kind, file_id)
        plex.scan(section, plex_paths.ToPlex(lambda: conn).map(posixpath.dirname(loser.path)))
        trash.expect(conn, section, key, keep[0])


def may_delete(path: str | None) -> bool:
    """Whether the folder of the file lets anything be deleted from it."""
    return path is not None and os.access(os.path.dirname(path), os.W_OK | os.X_OK)


def _delete(conn: sqlite3.Connection, path: str, keep: list[str]) -> bool:
    try:
        result = delete_tracked_files(
            [{"path": path}],
            allowed_roots=configured_delete_roots(),
            protected_paths=keep,
            note=partial(note_removal, conn),
        )
    except DeletionRefused as exc:
        logger.warning("parted.second_copy_refused error=%s", exc)
        return False
    return not result.failed


def _size(path: str) -> int | None:
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def _media_items(
    conn: sqlite3.Connection, kind: str, title_id: int, seasons: set[int | None]
) -> list[sqlite3.Row]:
    table = "engine_movies" if kind == "movie" else "engine_series"
    rows = conn.execute(
        f"SELECT m.* FROM media_items m JOIN {table} t ON t.tmdb_id = m.tmdb_id"  # nosec B608
        " WHERE t.id = ? AND (m.media_type = 'movie') = ?",
        (title_id, kind == "movie"),
    ).fetchall()
    return [r for r in rows if kind == "movie" or r["season_number"] in seasons]


def _watched(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    seasons: set[int | None],
    secret_key: str,
) -> bool:
    """Whether the title plays now, or that cannot be told."""
    playing = playing_now(conn, lambda: plex_sessions(conn, secret_key))
    return not playing.readable or any(
        r["id"] in playing.media_ids or r["show_rating_key"] in playing.show_keys
        for r in _media_items(conn, kind, title_id, seasons)
    )


def _in_plex(
    conn: sqlite3.Connection,
    plex: PlexClient,
    kind: str,
    title_id: int,
    seasons: set[int | None],
    path: str,
) -> tuple[str, str] | None:
    """The library and the Plex item that show the file and reach it; None where none does."""
    theirs = plex_paths.ToPlex(lambda: conn).map(path)
    for item in _media_items(conn, kind, title_id, seasons):
        if kind == "movie":
            keys = [item["plex_rating_key"]]
        else:
            keys = [e["key"] for e in json.loads(item["episode_keys"] or "[]")]
        for key in keys:
            if any(f.path == theirs and f.there for f in plex.files_of(key)):
                return str(item["plex_library_id"]), key
    return None


def _better(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    one: _File,
    others: list[_File],
    now: datetime,
) -> bool:
    """Whether *one* is better than every one of *others* by the order releases are ranked in."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    row = conn.execute(f"SELECT tmdb_id FROM {table} WHERE id = ?", (title_id,)).fetchone()  # nosec B608
    try:
        ctx = context.load_context(
            conn,
            context.unit_for(conn, TitleKey("movie" if kind == "movie" else "tv", row["tmdb_id"])),
            now,
        )
    except (context.NoProfile, UnknownTitle, ValueError):
        return False

    def order(file: _File) -> tuple[object, ...]:
        standing = file_standing(file.row, ctx.merged, ctx.original_language)
        rank = ctx.merged.rank(standing.quality)
        return (
            standing.sound,
            standing.third,
            -(rank if rank is not None else -1),
            -standing.revision.real,
            -standing.revision.version,
            not file.row["dolby_vision"],
            not file.row["hdr"],
        )

    return all(order(one) < order(other) for other in others)
