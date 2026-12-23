"""The moves of files that lie under one show to the other show of its name that they are of, as a
person starts, stops and turns them back. ``importing.mover`` carries them out."""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.library.mixed import Mixed
from mediaman.domain.engine.state import own_transaction

RUNNING, STOPPED, DONE, CLOSED = "running", "stopped", "done", "closed"
# The steps of a file. From claimed on its show's episodes have it no more, and from recorded on
# the other show's have it.
PLANNED, CLAIMED, RECORDED, MOVED, LEFT = "planned", "moving", "recorded", "moved", "left"

STOP, GO_ON, MOVE_BACK, GET_MISSING, CLOSE = "stop", "go_on", "move_back", "get_missing", "close"


#: Why a file waits: someone may be watching it. Not told as stuck, for it only takes its time.
WATCHED = "watched"
#: Of a moved file: what lay beside it could not be moved, and stays.
BESIDE = "beside"

Places = tuple[tuple[int, int], ...]


class Refused(Exception):
    """The press does not fit; *code* says why, as the page knows it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Lacks:
    """The episodes of the first show whose file went with a move, and that have none now."""

    places: tuple[tuple[int, int], ...]
    #: Those nobody has asked for.
    not_wanted: tuple[tuple[int, int], ...]
    #: About how large their right copies are.
    bytes: int


@dataclass(frozen=True)
class Move:
    row: sqlite3.Row
    moved: int
    to_go: int
    #: The episodes of each file that stays, and why it does.
    left: tuple[tuple[Places, str], ...]
    #: Those of each file that cannot go on now, by the first show's numbers, and why: a reason and
    #: its words.
    stuck: tuple[tuple[Places, str, str], ...]
    #: Those of each file whose subtitles could not be moved after it.
    bare: tuple[Places, ...]
    #: Why nothing goes on now, as in ``stuck``.
    waiting: tuple[str, str] | None
    lacks: Lacks | None

    @property
    def presses(self) -> list[str]:
        state, back = self.row["state"], self.row["back"]
        if state == RUNNING:
            return [STOP]
        found = [GO_ON] if state == STOPPED else []
        if self.moved and not back:
            found.append(MOVE_BACK)
        if state == DONE and self.lacks and self.lacks.not_wanted:
            found.append(GET_MISSING)
        return [*found, CLOSE]


def begin(conn: sqlite3.Connection, asked: Mixed, now: str) -> None:
    """Start the move of the files of a question that are surely the other show's and have a place
    there. A second press changes nothing."""
    if asked.other is None or asked.other.tmdb_id is None or not (asked.plan and asked.plan.goes):
        raise Refused("not_found")
    series_id, other = asked.line.title_id, asked.other
    marks = ", ".join("?" for _ in asked.plan.goes)
    with own_transaction(conn):
        _refuse_two(conn, 0, {series_id, other.series_id}, other.tmdb_id)
        move_id = conn.execute(
            "INSERT INTO show_moves (series_id, other_id, other_tmdb_id, title, other, state,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (series_id, other.series_id, other.tmdb_id, asked.line.title, other.label, RUNNING,
             now, now),
        ).lastrowid  # fmt: skip
        held: dict[int, list[tuple[int, int]]] = {}
        files = conn.execute(
            "SELECT e.id AS episode_id, e.monitored, f.* FROM engine_episode_files f"
            f" JOIN engine_episodes e ON e.file_id = f.id WHERE f.id IN ({marks})"
            " ORDER BY e.season_number, e.episode_number, e.id",
            tuple(asked.plan.goes),
        ).fetchall()
        for row in files:
            held.setdefault(row["id"], []).append((row["episode_id"], row["monitored"]))
        rows = {row["id"]: row for row in files}
        conn.executemany(
            "INSERT INTO show_move_files (move_id, file_id, source_path, from_episodes, shown_at,"
            " marks) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    move_id,
                    file_id,
                    rows[file_id]["relative_path"],
                    json.dumps(episodes),
                    json.dumps(sorted(asked.plan.goes[file_id])),
                    json.dumps(
                        [
                            rows[file_id][mark]
                            for mark in ("other_show", "other_show_state", "other_show_why")
                        ]
                    ),
                )
                for file_id, episodes in held.items()
            ],
        )


def load(conn: sqlite3.Connection, move_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM show_moves WHERE id = ?", (move_id,)
    ).fetchone()
    return row


def press(conn: sqlite3.Connection, move_id: int, what: str, now: str) -> None:
    """Stop a move, go on with it, turn it back or put it away. The same press twice changes
    nothing. Raises ``Refused`` for one that does not fit."""
    with own_transaction(conn):
        row = load(conn, move_id)
        if row is None or (row["state"] == CLOSED and what != CLOSE):
            raise Refused("not_found")
        state, back = row["state"], row["back"]
        if what == STOP and state in (RUNNING, STOPPED):
            to = STOPPED
        elif what == GO_ON and state in (RUNNING, STOPPED):
            to = RUNNING
        elif what == MOVE_BACK and state in (RUNNING, STOPPED, DONE) and (back or state != RUNNING):
            if state == DONE and back:
                return
            to, back = RUNNING, 1
            _refuse_two(conn, move_id, {row["series_id"], row["other_id"]}, row["other_tmdb_id"])
            turn_back(conn, move_id)
        elif what == CLOSE and state != RUNNING:
            to = CLOSED
        else:
            raise Refused("not_now")
        if (to, back) != (state, row["back"]):
            conn.execute(
                "UPDATE show_moves SET state = ?, back = ?, waiting = NULL,"
                " doubted_since = NULL, updated_at = ?"
                " WHERE id = ?",
                (to, back, now, move_id),
            )
            # What was stuck is tried again at once.
            conn.execute(
                "UPDATE show_move_files SET waiting = NULL, tries = 0, retry_at = NULL,"
                " doubted_since = NULL"
                " WHERE move_id = ?",
                (move_id,),
            )


def _refuse_two(
    conn: sqlite3.Connection, move_id: int, shows: Collection[int | None], tmdb_id: int | None
) -> None:
    """Only one move at a time of any of *shows* or to it, the last of which may not be in the
    library yet and has that *tmdb_id*."""
    for other in conn.execute(
        "SELECT series_id, other_id, other_tmdb_id FROM show_moves WHERE state IN (?, ?)"
        " AND id != ?",
        (RUNNING, STOPPED, move_id),
    ):
        ids = {other["series_id"], other["other_id"]} - {None}
        if ids & set(shows) or other["other_tmdb_id"] == tmdb_id:
            raise Refused("moving")


def turn_back(conn: sqlite3.Connection, move_id: int) -> None:
    """Have what was moved go back."""
    conn.execute(
        "UPDATE show_move_files SET step = ?, back = 1, reason = NULL, waiting = NULL, tries = 0,"
        " retry_at = NULL WHERE move_id = ? AND step IN (?, ?) AND back = 0",
        (PLANNED, move_id, RECORDED, MOVED),
    )


def listed(conn: sqlite3.Connection) -> list[Move]:
    """Every move a person has not put away, oldest first."""
    rows = conn.execute("SELECT * FROM show_moves WHERE state != ? ORDER BY id", (CLOSED,))
    return [read(conn, row) for row in rows.fetchall()]


def read(conn: sqlite3.Connection, row: sqlite3.Row) -> Move:
    files = conn.execute(
        "SELECT * FROM show_move_files WHERE move_id = ? AND back = ? ORDER BY id",
        (row["id"], row["back"]),
    ).fetchall()

    def at(file: sqlite3.Row) -> Places:
        return _places(conn, [i for i, _ in json.loads(file["from_episodes"])])

    left = [(at(f), f["reason"]) for f in files if f["step"] == LEFT]
    going = [f for f in files if f["step"] not in (LEFT, MOVED)]
    said = [(at(f), json.loads(f["waiting"])) for f in going if f["waiting"]]
    stuck = [(places, str(why), str(text)) for places, (why, text) in said if why != WATCHED]
    waiting = json.loads(row["waiting"]) if row["waiting"] else None
    if waiting is None and said and len(said) == len(going):
        waiting = said[0][1]
    moved = [f for f in files if f["step"] == MOVED]
    shown = moved and not row["back"] and row["state"] != RUNNING
    return Move(
        row=row,
        moved=len(moved),
        to_go=len(files) - len(moved) - len(left),
        left=tuple(left),
        stuck=tuple(stuck),
        bare=tuple(at(f) for f in files if f["step"] == MOVED and f["reason"] == BESIDE),
        waiting=(waiting[0], waiting[1]) if waiting and row["state"] == RUNNING else None,
        lacks=_lacks(conn, moved) if shown else None,
    )


def _places(conn: sqlite3.Connection, ids: Collection[int]) -> Places:
    marks = ", ".join("?" for _ in ids)
    return tuple(
        (row["season_number"], row["episode_number"])
        for row in conn.execute(
            f"SELECT season_number, episode_number FROM engine_episodes WHERE id IN ({marks})"
            " ORDER BY season_number, episode_number",
            tuple(ids),
        )
    )


def _lacks(conn: sqlite3.Connection, moved: Iterable[sqlite3.Row]) -> Lacks | None:
    places, not_wanted, size = [], [], 0.0
    for file in moved:
        ids = [i for i, _ in json.loads(file["from_episodes"])]
        marks = ", ".join("?" for _ in ids)
        empty = conn.execute(
            "SELECT e.season_number, e.episode_number,"
            " e.monitored AND n.monitored AND s.monitored AND n.evicted_at IS NULL AS wanted,"
            " COALESCE(e.runtime_minutes, s.runtime_minutes) AS minutes FROM engine_episodes e"
            " JOIN engine_series s ON s.id = e.series_id JOIN engine_seasons n"
            " ON n.series_id = e.series_id AND n.season_number = e.season_number"
            f" WHERE e.id IN ({marks}) AND e.file_id IS NULL",
            ids,
        ).fetchall()
        if not empty:
            continue
        at = [(e["season_number"], e["episode_number"]) for e in empty]
        places += at
        not_wanted += [place for place, e in zip(at, empty, strict=True) if not e["wanted"]]
        size += _about(conn, file, empty)
    if not places:
        return None
    return Lacks(tuple(sorted(places)), tuple(sorted(not_wanted)), int(size))


def _about(conn: sqlite3.Connection, file: sqlite3.Row, empty: Collection[sqlite3.Row]) -> float:
    """About how large the right copies of the *empty* episodes are, if as good as the *file*."""
    size = float(file["size_bytes"] or 0)
    row = conn.execute(
        "SELECT length_seconds FROM engine_episode_files WHERE id = ?", (file["file_id"],)
    ).fetchone()
    minutes = [e["minutes"] for e in empty]
    if row is None or not row["length_seconds"] or not all(minutes):
        return size
    return float(size * sum(minutes) * 60 / row["length_seconds"])


def moved_to(conn: sqlite3.Connection, since: str) -> set[str]:
    """The folders the moves gone on with *since* brought files to, there or back, in which a copy
    cut short may have left its part."""
    folders: dict[int, str | None] = {}
    found = set()
    for row in conn.execute(
        "SELECT m.series_id, f.source_path, m.other_id, f.target_path"
        " FROM show_move_files f JOIN show_moves m ON m.id = f.move_id"
        " WHERE f.target_path IS NOT NULL AND m.updated_at >= ?",
        (since,),
    ).fetchall():
        for show, path in ((row[0], row[1]), (row[2], row[3])):
            if show not in folders:
                folders[show] = store.get_title_path(conn, "series", show)
            if folder := folders[show]:
                found.add(posixpath.dirname(posixpath.join(folder, path)))
    return found


def is_moving(conn: sqlite3.Connection, file_id: int) -> bool:
    """Whether the file is one of a move that is under way."""
    return (
        conn.execute(
            "SELECT 1 FROM show_move_files f JOIN show_moves m ON m.id = f.move_id"
            " WHERE f.file_id = ? AND m.state = ? AND m.back = 0",
            (file_id, RUNNING),
        ).fetchone()
        is not None
    )


def questions(conn: sqlite3.Connection) -> list[namesakes.Line]:
    """The questions about whose files a show has: not of one whose files are being moved."""
    busy = namesakes.moving(conn)
    return [
        line
        for line in namesakes.lines(conn)
        if line.asks and not line.film and not line.dubbed and line.title_id not in busy
    ]
