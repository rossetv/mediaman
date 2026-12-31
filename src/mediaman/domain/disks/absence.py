"""A disk that goes away: how long it has been missing, who is asked, what "gone" does.

Nothing is deleted, moved or downloaded because a disk is away. Only once it counts as gone do
its films and episodes let go of their files, and nothing is ever written to the disk itself.
"""

from __future__ import annotations

import contextlib
import json
import logging
import posixpath
import sqlite3
from collections.abc import Collection, Iterable
from datetime import datetime
from typing import NamedTuple

from mediaman.domain.disks import adding, clock
from mediaman.domain.engine import state
from mediaman.domain.engine.library import parted, places, plex_paths, presence, store
from mediaman.domain.engine.library.wanted import _ONLY_WHAT_IS_ASKED, _evict_season
from mediaman.domain.eviction.kept import kept_under_another_key
from mediaman.domain.library.metadata.plex import PlexClient
from mediaman.domain.library.scanner.repository._protection import (
    is_protected,
    is_show_kept_pure,
)
from mediaman.domain.mail import disks as mail
from mediaman.platform.db import write_transaction
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import record_deleted_media
from mediaman.shared.evicted import GONE_DETAIL
from mediaman.shared.time import now_iso, parse_iso_utc

logger = logging.getLogger(__name__)

_STATES = ("in_use", "emptying", "empty", "gone")


class Refused(Exception):
    """What was asked cannot be done now; the words say why, for a person."""


class _Held(NamedTuple):
    """A film or a season with files on the disk, as "gone" treats it."""

    kind: str  # movie | tv
    title_id: int
    season: int | None
    #: The film's id, or those of the season's episodes whose file is there.
    slots: tuple[int, ...]
    #: kept | partly | others
    fate: str


def look(
    conn: sqlite3.Connection, plex: PlexClient | None, now: datetime, *, secret_key: str
) -> None:
    """Look at every disk, each minute: count how long one has been missing, ask, count it as
    gone, or give its titles back once it is there."""
    away = set(presence.away(conn))
    seen = [(d, _there(conn, d, away)) for d in places.disks(conn, *_STATES)]
    for disk, there in seen:
        if there is None:
            continue
        if there:
            _back(conn, disk, now)
            continue
        others = any(
            found is True and other.id != disk.id and other.state in ("in_use", "emptying")
            for other, found in seen
        )
        _missing(conn, plex, disk, now, others, secret_key)
    if plex is not None:
        parted.settle_copies(conn, plex, now=now, secret_key=secret_key)


def _there(conn: sqlite3.Connection, disk: places.Disk, away: set[str]) -> bool | None:
    """Whether the disk is there; None where that cannot be told yet: it may be waking, or no
    folder of it is on record."""
    folders = [root.path for root in disk.roots]
    if not folders:
        return None
    for folder in folders:
        # A folder mediaman may not open says nothing of the disk being out.
        if folder not in away or presence.why_away(conn, folder) == presence.CLOSED.format(
            folder=folder
        ):
            return True
    return None if any(presence.waking(folder) for folder in folders) else False


def _row(conn: sqlite3.Connection, disk_id: int) -> sqlite3.Row:
    row: sqlite3.Row = conn.execute(
        "SELECT * FROM engine_disks WHERE id = ?", (disk_id,)
    ).fetchone()
    return row


def _absence(row: sqlite3.Row) -> clock.Absence:
    return clock.Absence(
        away_since=parse_iso_utc(row["away_since"]),
        away_seconds=row["away_seconds"] or 0,
        looked_at=parse_iso_utc(row["looked_at"]),
        asked_at=parse_iso_utc(row["asked_at"]),
        answer=row["answer"],
        back_at=parse_iso_utc(row["back_at"]),
    )


def _store(conn: sqlite3.Connection, disk_id: int, absence: clock.Absence) -> None:
    columns = absence._asdict()
    values = [v.isoformat() if isinstance(v, datetime) else v for v in columns.values()]
    conn.execute(
        f"UPDATE engine_disks SET {', '.join(f'{c} = ?' for c in columns)} WHERE id = ?",  # nosec B608
        (*values, disk_id),
    )


def _back(conn: sqlite3.Connection, disk: places.Disk, now: datetime) -> None:
    """The disk is there: it is in use again if it counted as gone, and its titles come back."""
    with write_transaction(conn):
        row = _row(conn, disk.id)
        absence = clock.step(_absence(row), missing=False, counts=False, now=now)
        if row["state"] == "gone":
            was = json.loads(row["gone_said"] or "{}").get("was", "in_use")
            conn.execute(
                "UPDATE engine_disks SET state = ?, gone_at = NULL, gone_said = NULL WHERE id = ?",
                (was, disk.id),
            )
            if was == "in_use":
                adding.taken_back(conn, disk.id)
        parted_here = conn.execute(
            "SELECT 1 FROM engine_parted_files p"
            " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
            " JOIN engine_root_folders r ON r.id = f.root_folder_id WHERE r.disk_id = ?",
            (disk.id,),
        ).fetchone()
        if parted_here and absence.back_at is None:
            absence = absence._replace(back_at=now)
        if absence != _absence(row):
            _store(conn, disk.id, absence)
        if row["away_since"] is not None:
            conn.execute("UPDATE engine_disks SET plex_sees = NULL WHERE id = ?", (disk.id,))
    if parted_here:
        parted.rejoin(conn, disk.id)


def _missing(
    conn: sqlite3.Connection,
    plex: PlexClient | None,
    disk: places.Disk,
    now: datetime,
    others: bool,
    secret_key: str,
) -> None:
    """Count the first hour of the absence, ask, and from the question on count the week."""
    # What Plex reads on another disk in its place says nothing of this one.
    if presence.is_replaced(conn, disk.id):
        plex_sees: int | None = 0
    else:
        plex_sees = _plex_sees(conn, plex, disk, _row(conn, disk.id))
    # Where Plex reads it, it is back for everybody but mediaman, so the time does not count.
    counts = others and plex_sees != 1
    can_ask = counts and _replaceable(conn, disk)
    with write_transaction(conn):
        row = _row(conn, disk.id)
        before = _absence(row)
        if before.asked_at is not None:
            counts = can_ask
        elif clock.asks(before):
            counts = False
        absence = clock.step(before, missing=True, counts=counts, now=now)
        if (
            can_ask
            and row["state"] in ("in_use", "emptying")
            and absence.asked_at is None
            and clock.asks(absence)
        ):
            absence = absence._replace(asked_at=now, away_seconds=0)
        _store(conn, disk.id, absence)
        conn.execute("UPDATE engine_disks SET plex_sees = ? WHERE id = ?", (plex_sees, disk.id))
    if row["state"] == "gone":
        _cancel_downloads(conn, disk, before=row["gone_at"])
        _tell_gone(conn, disk, secret_key, now)
        return
    if row["state"] == "empty":
        if plex is not None:
            with contextlib.suppress(Refused):  # its folders are not out of Plex yet
                take_off(conn, plex, disk.id)
        return
    if not can_ask or absence.asked_at is None or absence.away_since is None:
        return
    if clock.is_gone(absence):
        if _replaceable(conn, disk, there=True):
            count_as_gone(conn, disk.id)
            _tell_gone(conn, disk, secret_key, now)
    elif absence.answer != "coming":
        mail.send(
            conn,
            secret_key,
            "asked",
            disk.name,
            once=f"{disk.id}:{absence.away_since.isoformat()}",
            on=clock.counts_on(absence, now),
            now=now,
        )


def _tell_gone(conn: sqlite3.Connection, disk: places.Disk, secret_key: str, now: datetime) -> None:
    row = _row(conn, disk.id)
    said = json.loads(row["gone_said"] or "{}")
    mail.send(
        conn,
        secret_key,
        "gone",
        disk.name,
        once=f"{disk.id}:{row['away_since'] or row['gone_at']}",
        kept=said.get("kept", 0),
        partly=said.get("partly", 0),
        others=said.get("others", 0),
        now=now,
    )


# --- What Plex says of a disk that mediaman cannot see ---


def _plex_sees(
    conn: sqlite3.Connection, plex: PlexClient | None, disk: places.Disk, row: sqlite3.Row
) -> int | None:
    """1 where Plex reads the disk, 0 where it does not, None while not known. A Plex that does
    not answer leaves what was known."""
    before: int | None = row["plex_sees"]
    if plex is None:
        return before
    try:
        to_plex = plex_paths.ToPlex(lambda: conn)
        if row["state"] != "gone":
            found = _a_file(conn, disk)
            return before if found is None else int(plex.reads(found[0], to_plex.map(found[1])))
        folder = _a_folder(conn, disk)
        if folder is None:
            return before
        if not plex.finds_folder(to_plex.map(folder)):
            return 0
        # Plex may list what it remembers, so it counts only after it did not find it once.
        return 1 if before is not None else None
    except Exception:
        logger.warning("disks.plex_not_asked disk=%s", disk.id, exc_info=True)
        return before


def _a_file(conn: sqlite3.Connection, disk: places.Disk) -> tuple[str, str] | None:
    """The Plex item and path of one file on the disk."""
    for root in disk.roots:
        prefix = root.path.rstrip("/") + "/"
        row = conn.execute(
            "SELECT media_type, plex_rating_key, file_path, episode_keys FROM media_items"
            " WHERE substr(file_path, 1, ?) = ? ORDER BY id LIMIT 1",
            (len(prefix), prefix),
        ).fetchone()
        if row is None:
            continue
        if row["media_type"] == "movie":
            return row["plex_rating_key"], row["file_path"]
        for episode in json.loads(row["episode_keys"] or "[]"):
            if episode.get("path"):
                return episode["key"], episode["path"]
    return None


def _a_folder(conn: sqlite3.Connection, disk: places.Disk) -> str | None:
    """The folder of one title that had a file on the disk."""
    row = conn.execute(
        "SELECT f.path FROM engine_parted_files p"
        " JOIN engine_file_places f ON f.kind = p.kind AND f.file_id = p.file_id"
        " JOIN engine_root_folders r ON r.id = f.root_folder_id"
        " WHERE r.disk_id = ? AND f.path IS NOT NULL LIMIT 1",
        (disk.id,),
    ).fetchone()
    return None if row is None else posixpath.dirname(row["path"])


# --- The answers, and "gone" ---


def _libraries(conn: sqlite3.Connection, root: places.Root) -> set[str]:
    rows = conn.execute(
        "SELECT plex_library_id FROM engine_library_settings WHERE root_folder_id = ?", (root.id,)
    )
    return {str(r[0]) for r in rows} | ({root.library} if root.library else set())


def _replaceable(conn: sqlite3.Connection, disk: places.Disk, *, there: bool = False) -> bool:
    """Whether each of the disk's libraries has another disk: else "gone" brings nothing back.
    With *there* only a disk that is not away itself counts."""
    mine = {lib for root in disk.roots for lib in _libraries(conn, root)}
    away = set(presence.away(conn)) if there else set()
    elsewhere = {
        lib
        for other in places.disks(conn, "in_use")
        if other.id != disk.id and (not there or _there(conn, other, away))
        for root in other.roots
        for lib in _libraries(conn, root)
    }
    return bool(mine) and mine <= elsewhere


def answer(conn: sqlite3.Connection, disk_id: int, said: str) -> None:
    """Note that an admin said the disk that is away is coming back: it is waited for."""
    if said != "coming":
        raise ValueError(f"unknown answer: {said!r}")
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_disks SET answer = ? WHERE id = ? AND away_since IS NOT NULL",
            (said, disk_id),
        )


def would_leave(conn: sqlite3.Connection, disk_id: int) -> tuple[int, int, int]:
    """How many kept titles would be downloaded again if the disk counted as gone, how many
    seasons that are partly elsewhere, and how many titles would leave the library."""
    fates = [h.fate for h in _holds(conn, disk_id)]
    return fates.count("kept"), fates.count("partly"), fates.count("others")


def count_as_gone(conn: sqlite3.Connection, disk_id: int, by: str = "week") -> None:
    """Have every film and episode on the disk that is away let go of its file, keep the kept
    ones wanted and mark the others as evicted, all in one transaction. *by* is ``week`` or
    ``person``. Refused unless it is away and each of its libraries has another disk."""
    # Imported here: the mover imports what this does.
    from mediaman.domain.disks import moves

    if by == "person":
        # The last look may be a minute old, and the disk back since.
        seen = places.disk(conn, disk_id)
        if seen is not None and _there(conn, seen, set(presence.away(conn))):
            raise Refused("This disk is back.")
    with write_transaction(conn):
        disk = places.disk(conn, disk_id)
        row = None if disk is None else _row(conn, disk_id)
        if (
            disk is None
            or row is None
            or disk.state not in ("in_use", "emptying")
            or row["away_since"] is None
            or not _replaceable(conn, disk)
        ):
            raise Refused("This disk can’t be counted as gone now.")
        moves.disk_gone(conn, disk_id)
        now = now_iso()
        conn.execute(
            "UPDATE engine_moves SET state = 'cancelled', updated_at = ?"
            " WHERE (from_disk = ? OR to_disk = ?) AND state IN ('queued', 'copying', 'copied')",
            (now, disk_id, disk_id),
        )
        held = _holds(conn, disk_id)
        for one in held:
            _let_go(conn, disk, one, now)
        fates = [one.fate for one in held]
        said = {fate: fates.count(fate) for fate in ("kept", "partly", "others")}
        conn.execute(
            "UPDATE engine_disks SET state = 'gone', gone_at = ?, gone_said = ?, plex_sees = NULL,"
            " back_at = NULL WHERE id = ?",
            (now, json.dumps({**said, "by": by, "was": disk.state}), disk_id),
        )
    _cancel_downloads(conn, disk, before=now)


def _holds(conn: sqlite3.Connection, disk_id: int) -> list[_Held]:
    movies = conn.execute(
        "SELECT m.id, m.tmdb_id FROM engine_movies m"
        " JOIN engine_file_places p ON p.kind = 'movie' AND p.file_id = m.file_id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = ?",
        (disk_id,),
    ).fetchall()
    held = [
        _Held(
            "movie",
            m["id"],
            None,
            (m["id"],),
            "kept" if _kept(conn, m["tmdb_id"], None) else "others",
        )
        for m in movies
    ]
    seasons: dict[tuple[int, int, int], list[int]] = {}
    for e in conn.execute(
        "SELECT e.id, e.series_id, e.season_number, s.tmdb_id FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = e.file_id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id WHERE r.disk_id = ?"
        " ORDER BY e.id",
        (disk_id,),
    ):
        seasons.setdefault((e["series_id"], e["season_number"], e["tmdb_id"]), []).append(e["id"])
    for (series_id, season, tmdb_id), slots in seasons.items():
        elsewhere = conn.execute(
            "SELECT 1 FROM engine_episodes e"
            " JOIN engine_file_places p ON p.kind = 'episode' AND p.file_id = e.file_id"
            " JOIN engine_root_folders r ON r.id = p.root_folder_id"
            " LEFT JOIN engine_disks d ON d.id = r.disk_id"
            " WHERE e.series_id = ? AND e.season_number = ?"
            " AND r.disk_id IS NOT ? AND d.state IS NOT 'gone'",
            (series_id, season, disk_id),
        ).fetchone()
        fate = "kept" if _kept(conn, tmdb_id, season) else "partly" if elsewhere else "others"
        held.append(_Held("tv", series_id, season, tuple(slots), fate))
    return held


def _items(conn: sqlite3.Connection, tmdb_id: int, season: int | None) -> list[sqlite3.Row]:
    """What the library lists the film, or the season of the show, as."""
    return conn.execute(
        "SELECT * FROM media_items WHERE tmdb_id = ? AND (media_type = 'movie') = ?"
        " AND (? IS NULL OR season_number = ?)",
        (tmdb_id, season is None, season, season),
    ).fetchall()


def _kept(conn: sqlite3.Connection, tmdb_id: int, season: int | None) -> bool:
    items = _items(conn, tmdb_id, season)
    return any(
        is_protected(conn, i["id"]) or is_show_kept_pure(conn, i["show_rating_key"]) for i in items
    ) or bool(kept_under_another_key(conn, [i["id"] for i in items]))


def _let_go(conn: sqlite3.Connection, disk: places.Disk, one: _Held, now: str) -> None:
    movie = one.kind == "movie"
    kind = "movie" if movie else "episode"
    if one.fate != "others":
        parted.part(conn, kind, one.slots, "gone")
        if movie:
            conn.execute("UPDATE engine_movies SET monitored = 1 WHERE id = ?", (one.title_id,))
            conn.execute(state.RESET_ATTEMPTS_SQL, ("movie", one.title_id, -1, now))
        else:
            assert one.season is not None
            _switch_on(conn, one.title_id, one.season)
            conn.executemany(
                "UPDATE engine_episodes SET monitored = 1 WHERE id = ?",
                [(slot,) for slot in one.slots],
            )
            conn.execute(state.RESET_ATTEMPTS_SQL, ("tv", one.title_id, one.season, now))
        return
    table = "engine_movies" if movie else "engine_series"
    tmdb_id = conn.execute(
        f"SELECT tmdb_id FROM {table} WHERE id = ?",
        (one.title_id,),  # nosec B608
    ).fetchone()[0]
    parted.part(conn, kind, one.slots, "gone", evicted_at=now)
    if movie:
        conn.execute(
            "UPDATE engine_movies SET evicted_at = ?, monitored = 0 WHERE id = ?",
            (now, one.title_id),
        )
    else:
        assert one.season is not None
        # ``wanted.evict`` commits on its own, and this is part of one transaction.
        _evict_season(conn, one.title_id, one.season, now, None)
    for item in _items(conn, tmdb_id, one.season):
        audit_id = log_audit(conn, item["id"], "evicted", GONE_DETAIL)
        record_deleted_media(
            conn,
            audit_id,
            media_type=item["media_type"],
            tmdb_id=item["tmdb_id"],
            tvdb_id=item["tvdb_id"],
            season_number=item["season_number"],
            title=item["title"],
        )


def _switch_on(conn: sqlite3.Connection, series_id: int, season: int) -> None:
    """Have what the season lost be looked for where the season or its show is not followed, and
    nothing else of either."""
    on = conn.execute(
        "SELECT 1 FROM engine_seasons n JOIN engine_series s ON s.id = n.series_id"
        " WHERE s.id = ? AND n.season_number = ? AND s.monitored AND n.monitored",
        (series_id, season),
    ).fetchone()
    if on is not None:
        return
    conn.execute(_ONLY_WHAT_IS_ASKED, (series_id,))
    of_season = (series_id, season)
    conn.execute(
        "UPDATE engine_episodes SET monitored = 0"
        " WHERE series_id = ? AND season_number = ? AND file_id IS NULL",
        of_season,
    )
    conn.execute(
        "UPDATE engine_seasons SET monitored = 1 WHERE series_id = ? AND season_number = ?",
        of_season,
    )
    conn.execute(
        "UPDATE engine_series SET monitored = 1, monitor_new = 'none'"
        " WHERE id = ? AND monitored = 0",
        (series_id,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1')",
        (f"{store.ALONE}{series_id}:{season}",),
    )


def _cancel_downloads(conn: sqlite3.Connection, disk: places.Disk, *, before: str) -> None:
    """Cancel what was on its way to the disk when it counted as gone; what it was for is still
    wanted, so it is searched for again."""
    roots = [root.id for root in disk.roots]
    marks = ", ".join("?" * len(roots))
    rows = conn.execute(
        "SELECT g.id FROM engine_grabs g JOIN engine_grab_places p ON p.grab_id = g.id"  # nosec B608
        f" WHERE p.root_folder_id IN ({marks}) AND g.created_at <= ?"
        f" AND {state.UNFINISHED_SQL}",
        (*roots, before),
    ).fetchall()
    for row in rows:
        state.cancel_for_missing_disk(conn, row["id"], now_iso(), error=state.DISK_GONE)


# --- Taking a disk off the list ---


def take_off(conn: sqlite3.Connection, plex: PlexClient, disk_id: int) -> None:
    """Forget a disk that counts as gone, or an empty one that is unplugged: its folders, its
    files' rows and its own row. Each title and library that pointed at it gets another root.
    Refused while Plex still has its folders, since after this nobody remembers them."""
    disk = places.disk(conn, disk_id)
    if disk is None or disk.state not in ("gone", "empty"):
        raise Refused("Only a disk that counts as gone can be taken off the list.")
    _check_plex_forgot(conn, plex, disk)
    with write_transaction(conn):
        _forget_disk(conn, disk)


def _check_plex_forgot(conn: sqlite3.Connection, plex: PlexClient, disk: places.Disk) -> None:
    # Imported here: it imports what imports this.
    from mediaman.domain.disks import plex_folders

    stays = plex_folders.stays(_row(conn, disk.id)["setup"])
    roots = [root for root in disk.roots if disk.state != "empty" or root.id not in stays]
    to_plex = plex_paths.ToPlex(lambda: conn)
    # What is on record, not worked out: a folder that is gone reads like others of its name.
    theirs = {(root.plex_path or to_plex.map(root.path)).rstrip("/") for root in roots}
    sections = {lib for root in roots for lib in _libraries(conn, root)}
    try:
        listed = {path.rstrip("/") for section in sections for path in plex.folders(section)}
    except Exception as exc:
        raise Refused("Plex isn’t answering. Try again once it does.") from exc
    if theirs & listed:
        raise Refused("Its folders are still in Plex. Try again in a minute.")


def _other_root(
    conn: sqlite3.Connection, disk_id: int, libraries: Iterable[str], kind: str
) -> int | None:
    wanted = set(libraries)
    for other in places.disks(conn, "in_use"):
        if other.id == disk_id:
            continue
        for root in other.roots:
            if root.kind == kind and _libraries(conn, root) & wanted:
                return root.id
    return None


def _forget_disk(conn: sqlite3.Connection, disk: places.Disk) -> None:
    roots = [root.id for root in disk.roots]
    marks = ", ".join("?" * len(roots))
    # A file with no root of its own lies on its title's, so those are read before titles move.
    here = conn.execute(
        f"SELECT kind, file_id FROM engine_file_places WHERE root_folder_id IN ({marks})",  # nosec B608
        roots,
    ).fetchall()
    _drop_files(conn, [(r["kind"], r["file_id"]) for r in here])
    for root in disk.roots:
        libraries = _libraries(conn, root)
        for library in libraries:
            conn.execute(
                "UPDATE engine_library_settings SET root_folder_id = ?"
                " WHERE plex_library_id = ? AND root_folder_id = ?",
                (_other_root(conn, disk.id, [library], root.kind), library, root.id),
            )
        for table in ("engine_movies", "engine_series"):
            titles = conn.execute(
                f"SELECT id, plex_library_id FROM {table} WHERE root_folder_id = ?",  # nosec B608
                (root.id,),
            ).fetchall()
            for title in titles:
                own = [title["plex_library_id"]] if title["plex_library_id"] else libraries
                conn.execute(
                    f"UPDATE {table} SET root_folder_id = ? WHERE id = ?",  # nosec B608
                    (_other_root(conn, disk.id, own, root.kind), title["id"]),
                )
    conn.execute(
        "UPDATE engine_moves SET state = 'cancelled', updated_at = ?"
        " WHERE (from_disk = ? OR to_disk = ?) AND state NOT IN ('done', 'failed', 'cancelled')",
        (now_iso(), disk.id, disk.id),
    )
    conn.execute(f"DELETE FROM engine_root_folders WHERE id IN ({marks})", roots)  # nosec B608
    conn.execute("DELETE FROM engine_disks WHERE id = ?", (disk.id,))


def _drop_files(conn: sqlite3.Connection, files: Collection[tuple[str, int]]) -> None:
    for kind, file_id in files:
        table = "engine_movie_files" if kind == "movie" else "engine_episode_files"
        conn.execute(
            "DELETE FROM engine_parted_files WHERE kind = ? AND file_id = ?", (kind, file_id)
        )
        conn.execute(f"UPDATE {table} SET replaced_by = 0 WHERE replaced_by = ?", (file_id,))  # nosec B608
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (file_id,))  # nosec B608
