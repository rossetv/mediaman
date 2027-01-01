"""How far titles may go for the room the fast disks keep ready for new ones.

Each title that goes for it is paid for from a credit, which only what mediaman downloads fills.
So none goes for what somebody else put on a disk, a disk that was added or a library that was
full before there was such room; and where what goes does not help, it ends by itself.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, NamedTuple

# Each byte of a new title gives back a little more than itself, or the room would never grow again
# once something else has taken of it.
_GIVES = 1.25

# In ``eviction_meta``: the credit as of the last look at the library.
_LAST = "ready:last"


class Room(NamedTuple):
    """The room the fast disks keep ready for new titles, together."""

    kept: int
    #: What those with less than their own lack of it.
    short: int
    #: Whether titles are to move off the fastest of them for it: once one has its own, none are.
    wanted: bool


class _Last(NamedTuple):
    credit: int
    #: The bytes the library held.
    held: int
    #: The newest file of a film, and of an episode, by its id.
    movie: int
    episode: int
    #: The disks the library is on.
    disks: list[int]


def credit(conn: sqlite3.Connection, room: Room, *, gone: int = 0) -> int:
    """The bytes that may go now, by what the library gained since the last look, in which *gone*
    at least went from it. Where there are any, the next title may go whatever its size: one
    larger than all that may ever go would else hold up the rest. Commits."""
    last = _last(conn)
    now = conn.execute(
        # A file that another took the place of is as good as deleted.
        "WITH f AS (SELECT 'movie' AS kind, id, size_bytes, imported_from_grab_id AS grab_id"
        " FROM engine_movie_files WHERE replaced_by IS NULL"
        " UNION ALL SELECT 'episode', id, size_bytes, imported_from_grab_id"
        " FROM engine_episode_files WHERE replaced_by IS NULL),"
        " held AS (SELECT f.size_bytes, f.id > CASE f.kind WHEN 'movie' THEN ?1 ELSE ?2 END AS new,"
        " g.origin = 'upgrade' AS better FROM f LEFT JOIN engine_grabs g ON g.id = f.grab_id"
        " JOIN engine_file_places p ON p.kind = f.kind AND p.file_id = f.id"
        " JOIN engine_root_folders r ON r.id = p.root_folder_id"
        " JOIN engine_disks d ON d.id = r.disk_id WHERE d.shared = 1 AND d.state != 'gone')"
        " SELECT COALESCE(SUM(size_bytes), 0) AS held,"
        " COALESCE(SUM(size_bytes) FILTER (WHERE NOT new), 0) AS stayed,"
        # What nobody had mediaman download, such as what an added disk brought, is neither.
        " COALESCE(SUM(size_bytes) FILTER (WHERE new AND NOT better), 0) AS came,"
        " COALESCE(SUM(size_bytes) FILTER (WHERE new AND better), 0) AS better,"
        " (SELECT COALESCE(MAX(id), 0) FROM engine_movie_files) AS movie,"
        " (SELECT COALESCE(MAX(id), 0) FROM engine_episode_files) AS episode FROM held",
        (last.movie if last else 0, last.episode if last else 0),
    ).fetchone()
    disks = [
        row[0]
        for row in conn.execute(
            "SELECT id FROM engine_disks WHERE shared = 1 AND state != 'gone' ORDER BY id"
        )
    ]
    left, held = last.credit if last else 0, now["held"]
    # A title that goes for the room is charged in full, though it may be larger than all of it.
    least = min(left - gone, -room.kept)
    if last and last.disks == disks:
        went = max(last.held - now["stayed"], 0)
        # A better copy makes up for what it replaced, and for no more, as it is to cost no title.
        left += int(_GIVES * now["came"]) - max(went - now["better"], gone, 0)
        # What the library still has of it is not to be charged once more as that goes.
        held -= max(gone - went, 0)
    # Kept for later, it would be spent on what somebody else puts there then.
    left = min(max(left, least), room.kept if room.wanted else 0)
    seen = _Last(left, held, now["movie"], now["episode"], disks)
    if seen != last:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO eviction_meta (key, value) VALUES (?, ?)",
                (_LAST, json.dumps(seen._asdict())),
            )
    return left


def _last(conn: sqlite3.Connection) -> _Last | None:
    row = conn.execute("SELECT value FROM eviction_meta WHERE key = ?", (_LAST,)).fetchone()
    try:
        kept: dict[str, Any] = json.loads(row[0]) if row else {}
        credit, held, movie, episode = (
            int(kept[name]) for name in ("credit", "held", "movie", "episode")
        )
        return _Last(credit, held, movie, episode, list(kept["disks"]))
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        return None


def forget(conn: sqlite3.Connection) -> None:
    """Begin anew at the next look, as what comes while nothing is to go is no credit. Commits."""
    with conn:
        conn.execute("DELETE FROM eviction_meta WHERE key = ?", (_LAST,))
