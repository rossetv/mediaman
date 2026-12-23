"""Carries out the moves of ``library.moves``: each file goes from the show it lies under to the
one it is of, under the name mediaman gives it there, and Plex is asked to scan its two folders.

A file is claimed first: its episodes let go of it in one transaction with the note of where it
goes, so that no import takes it for a file to replace. Then it is moved, a rename wherever that
will do, and then the other show's episodes take it, in one transaction again. A crash anywhere
between is gone on from by what the disks hold. Nothing at a target is ever replaced, and only the
first copy of a file that had to be copied is deleted, once the second is checked and on record.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import posixpath
import sqlite3
import stat
import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from mediaman.domain.engine.api import EngineError
from mediaman.domain.engine.decide.profiles import file_quality
from mediaman.domain.engine.decide.whose import Show
from mediaman.domain.engine.importing import naming
from mediaman.domain.engine.importing.run import (
    _OPEN,
    _mounted,
    _plain_file,
    _season_folder,
    _size,
)
from mediaman.domain.engine.importing.select import VIDEO_EXTENSIONS
from mediaman.domain.engine.importing.transfer import (
    Failed,
    Failure,
    Outcome,
    rename_new,
    same_content,
    sync_placed,
    transfer,
)
from mediaman.domain.engine.importing.watching import Old, Playing, Watching
from mediaman.domain.engine.library import asking, mixed, moves, namesakes, presence, store
from mediaman.domain.engine.library.moves import CLAIMED, DONE, LEFT, MOVED, PLANNED, RECORDED
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.quality import Revision
from mediaman.domain.engine.state import own_transaction
from mediaman.domain.eviction.removed import note_removal
from mediaman.domain.library.scanner._sync_library import mark_replaced
from mediaman.platform.storage import unavailable_folder
from mediaman.platform.storage.disk_reads import DiskReads
from mediaman.shared.time import now_iso

logger = logging.getLogger(__name__)

#: How long a move that cannot go on is left alone, and a file that alone cannot: twice as long
#: with each try.
_WAIT = timedelta(minutes=1)
_LONGEST_WAIT = timedelta(hours=1)
#: How often what lies beside a file is tried before it is left where it was.
_TRIES_BESIDE = 4

GONE = "gone"
#: Another file is at its place than the one whose length was read.
CHANGED = "changed"
#: It would be another episode of the other show than a person was told.
RENUMBERED = "renumbered"
_EVICTED_NO_MORE = (
    "UPDATE engine_seasons SET evicted_at = NULL, evicted_by_audit_id = NULL"
    " WHERE evicted_at IS NOT NULL AND (series_id, season_number) IN"
    " (SELECT series_id, season_number FROM engine_episodes WHERE id = ?)"
)


#: The files of the move m that have not come to an end: one planned for the way the move does not
#: go was never moved.
_GOING = (
    "SELECT 1 FROM show_move_files f WHERE f.move_id = m.id"
    f" AND (f.step IN ('{CLAIMED}', '{RECORDED}') OR (f.step = '{PLANNED}' AND f.back = m.back))"
)


class _Wait(Exception):
    """The file, or with *whole* all the move, cannot go on now."""

    def __init__(self, reason: str, text: str, *, whole: bool = False) -> None:
        super().__init__(reason)
        self.reason, self.text, self.whole = reason, text, whole


class _Leave(Exception):
    """The file stays where it is."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Stopping(Exception):
    """mediaman is being stopped: a copy ends part-way."""


# For the page that asks, which a disk that hangs must not hold.
_places: DiskReads[frozenset[str]] = DiskReads(4, keeps=False)


@dataclass(frozen=True)
class _Side:
    series: sqlite3.Row
    root: str
    folder: str

    @property
    def id(self) -> int:
        return int(self.series["id"])

    @property
    def label(self) -> str:
        """Its name with its year, which tells it from the other."""
        return Show(self.series["title"], self.series["year"]).label


@dataclass(frozen=True)
class _Way:
    """One file's way: from *here* to *there*, which on the way back is the first show."""

    here: _Side
    there: _Side
    back: bool
    source: str
    target: str

    @property
    def at(self) -> str:
        return posixpath.join(self.here.folder, self.source)

    @property
    def to(self) -> str:
        return posixpath.join(self.there.folder, self.target)


class Mover:
    def __init__(
        self,
        connect: Callable[[], sqlite3.Connection],
        *,
        add_show: Callable[[sqlite3.Connection, int, int], object],
        playing: Playing,
        request_scan: Callable[[str], object],
        clock: Callable[[], str] = now_iso,
        move: Callable[..., Outcome] = transfer,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        """*add_show* adds the show of a TMDB id beside the one of an id of the library, with
        nothing of it wanted."""
        self._connect = connect
        self._add_show = add_show
        self._watching = Watching(playing, clock, since=_doubted_since, note=_doubt_since)
        self._request_scan = request_scan
        self._clock = clock
        self._transfer = move
        self._should_stop = should_stop
        self._one_at_a_time = threading.Lock()

    def due(self) -> bool:
        """Whether a move can be gone on with now."""
        return bool(self._due(self._connect()))

    def run(self) -> None:
        """Carry every move that is due as far as it goes."""
        if not self._one_at_a_time.acquire(blocking=False):
            return
        try:
            conn = self._connect()
            for move_id in self._due(conn):
                try:
                    self._carry(conn, move_id)
                except _Stopping:
                    return
        finally:
            self._one_at_a_time.release()

    def _due(self, conn: sqlite3.Connection) -> list[int]:
        since = (datetime.fromisoformat(self._clock()) - _WAIT).isoformat()
        rows = conn.execute(
            "SELECT id FROM show_moves m WHERE (state = ? OR EXISTS (SELECT 1 FROM show_move_files f"
            " WHERE f.move_id = m.id AND f.step IN (?, ?)))"
            " AND (waiting IS NULL OR updated_at <= ?)"
            # Not while all that is left waits, each for its own next try.
            f" AND (NOT EXISTS ({_GOING}) OR EXISTS ({_GOING}"
            " AND (f.retry_at IS NULL OR f.retry_at <= ?))) ORDER BY id",
            (moves.RUNNING, CLAIMED, RECORDED, since, self._clock()),
        )
        return [move_id for (move_id,) in rows.fetchall()]

    # --- one move -----------------------------------------------------------

    def _carry(self, conn: sqlite3.Connection, move_id: int) -> None:
        why = None
        try:
            self._go_through(conn, move_id)
        except _Wait as wait:
            why = json.dumps([wait.reason, wait.text])
        with own_transaction(conn):
            conn.execute(
                "UPDATE show_moves SET waiting = ?, updated_at = ? WHERE id = ?",
                (why, self._clock(), move_id),
            )
            ended = conn.execute(
                "UPDATE show_moves AS m SET state = ?, doubted_since = NULL WHERE id = ? AND state = ?"
                f" AND NOT EXISTS ({_GOING})",
                (DONE, move_id, moves.RUNNING),
            ).rowcount
            if ended:
                namesakes.judge_soon(conn)  # what stayed, or came back, is judged as it lies now

    def _go_through(self, conn: sqlite3.Connection, move_id: int) -> None:
        """Move every file that can go now. Raises ``_Wait`` for what holds up all of them; a file
        that alone cannot go on keeps none of the others."""
        move = self._turned(conn, move_id)
        for file in self._files(conn, move_id, CLAIMED, RECORDED):
            self._try(conn, file, partial(self._finish, conn, move, file))
        move = self._turned(conn, move_id)
        if move["state"] != moves.RUNNING:
            return
        if not move["back"]:
            try:
                move = self._ready(conn, move)
            except _Wait:
                raise
            except Exception:
                logger.exception("the move %s could not be made ready", move_id)
                raise _fault("something went wrong") from None
        for file in self._files(conn, move_id, PLANNED):
            if self._should_stop():
                return
            now = load_move(conn, move_id)
            if (now["state"], now["back"]) != (moves.RUNNING, move["back"]):
                return
            if file["back"] == move["back"]:  # else it was never moved
                self._try(conn, file, partial(self._start, conn, move, file))

    @staticmethod
    def _turned(conn: sqlite3.Connection, move_id: int) -> sqlite3.Row:
        """The move. Where it goes back, so does a file that was on its way as it was turned."""
        move = load_move(conn, move_id)
        if move["state"] == moves.RUNNING and move["back"]:
            with own_transaction(conn):
                moves.turn_back(conn, move_id)
        return move

    def _try(self, conn: sqlite3.Connection, file: sqlite3.Row, work: Callable[[], object]) -> None:
        """Do the *work* of a file whose turn it is, and note why where it cannot go on."""
        if file["retry_at"] is not None and file["retry_at"] > self._clock():
            return
        try:
            work()
            return
        except _Stopping:
            raise
        except _Wait as wait:
            if wait.whole:
                raise
            why = [wait.reason, wait.text]
        except Exception:
            logger.exception("file %s could not be moved", file["file_id"])
            fault = _fault("something went wrong")
            why = [fault.reason, fault.text]
        pause = min(_WAIT * 2 ** min(file["tries"], 10), _LONGEST_WAIT)
        if why[0] == moves.WATCHED:
            pause = _WAIT  # they may stop any moment
        retry = datetime.fromisoformat(self._clock()) + pause
        with own_transaction(conn):
            conn.execute(
                "UPDATE show_move_files SET waiting = ?, tries = tries + ?, retry_at = ?"
                # Unless it came to an end, or a person turned it back, meanwhile.
                " WHERE id = ? AND step IN (?, ?, ?) AND back = ?",
                (
                    json.dumps(why),
                    int(why[0] != moves.WATCHED),
                    retry.isoformat(),
                    file["id"],
                    PLANNED,
                    CLAIMED,
                    RECORDED,
                    file["back"],
                ),
            )

    @staticmethod
    def _files(conn: sqlite3.Connection, move_id: int, *steps: str) -> list[sqlite3.Row]:
        marks = ", ".join("?" for _ in steps)
        return conn.execute(
            f"SELECT * FROM show_move_files WHERE move_id = ? AND step IN ({marks}) ORDER BY id",
            (move_id, *steps),
        ).fetchall()

    def _ready(self, conn: sqlite3.Connection, move: sqlite3.Row) -> sqlite3.Row:
        """Have the other show in the library, and each file's episodes in it settled."""
        planned = [f for f in self._files(conn, move["id"], PLANNED) if f["to_episodes"] is None]
        other = _series_of(conn, move["other_tmdb_id"])
        if other is None and planned:
            try:
                self._add_show(conn, move["other_tmdb_id"], move["series_id"])
            except EngineError as exc:
                logger.warning("%s is not added yet: %s", move["other"], exc)
            other = _series_of(conn, move["other_tmdb_id"])
        if other is None and not planned:
            return move
        show = None if other is None else namesakes.load_show(conn, other["id"])
        if other is None or show is None or not show.episodes:
            raise _Wait(
                "adding",
                f"{move['other']} can’t be added to the library now. mediaman tries again.",
                whole=True,
            )
        if move["other_id"] != other["id"]:
            with own_transaction(conn):
                conn.execute(
                    "UPDATE show_moves SET other_id = ? WHERE id = ?", (other["id"], move["id"])
                )
        if store.get_title_path(conn, "series", other["id"]) is None:
            self._give_folder(conn, other, move["series_id"])
        if planned:
            self._settle_places(conn, move, planned, show)
        return load_move(conn, move["id"])

    @staticmethod
    def _give_folder(conn: sqlite3.Connection, other: sqlite3.Row, beside: int) -> None:
        first = store.get_series(conn, beside)
        root = other["root_folder_id"] or (first and first["root_folder_id"])
        if not root:
            return
        folder = store.free_folder(
            conn, "series", root,
            naming.title_folder(other["title"], other["year"], other["tmdb_id"]),
            year=other["year"], tmdb_id=other["tmdb_id"], tvdb_id=other["tvdb_id"],
        )  # fmt: skip
        store.set_title_path(conn, "series", other["id"], root, folder)

    @staticmethod
    def _settle_places(
        conn: sqlite3.Connection,
        move: sqlite3.Row,
        planned: Collection[sqlite3.Row],
        show: Show,
    ) -> None:
        """Write down where each file belongs, all at once: two that would be one episode are then
        two for good."""
        ids = {f["file_id"] for f in planned}
        files = [f for f in namesakes.files_of(conn, move["series_id"]) if f.row["id"] in ids]
        plan = mixed.plan_of(conn, files, show)
        at = _episodes_at(conn, show.series_id or 0)
        with own_transaction(conn):
            for file in planned:
                places = plan.goes.get(file["file_id"])
                if places is None:
                    _leave(conn, file, plan.stays.get(file["file_id"], GONE))
                elif json.dumps(sorted(places)) != file["shown_at"]:
                    _leave(conn, file, RENUMBERED)
                else:
                    conn.execute(
                        "UPDATE show_move_files SET to_episodes = ? WHERE id = ?",
                        (json.dumps([at[place] for place in sorted(places)]), file["id"]),
                    )

    # --- one file -----------------------------------------------------------

    def _start(self, conn: sqlite3.Connection, move: sqlite3.Row, file: sqlite3.Row) -> None:
        """Claim a file, and take it all the way."""
        try:
            way = self._way(conn, move, file)
            self._mounts(conn, way)
            self._nobody_watches(conn, way, file)
            size = self._ready_to_go(conn, way, file)
            _may_leave(way)
            with own_transaction(conn):
                self._claim(conn, way, file, size)
        except _Leave as stays:
            with own_transaction(conn):
                _leave(conn, file, stays.reason)
            return
        self._finish(conn, move, _file(conn, file["id"]))

    def _way(self, conn: sqlite3.Connection, move: sqlite3.Row, file: sqlite3.Row) -> _Way:
        first, other = _side(conn, move["series_id"]), _side(conn, move["other_id"])
        if first is None or other is None:
            raise _Leave(GONE)
        if file["back"]:
            return _Way(other, first, True, file["target_path"], file["source_path"])
        target = file["target_path"] if file["step"] != PLANNED else None
        source = file["source_path"]
        if not target:
            episodes = json.loads(file["to_episodes"])
            target = self._target(conn, other, file["file_id"], episodes, source)
        return _Way(first, other, False, source, target)

    @staticmethod
    def _target(
        conn: sqlite3.Connection,
        other: _Side,
        file_id: int,
        episode_ids: Collection[int],
        source: str,
    ) -> str:
        """The path in the other show's folder of the file at *source*, as an import would name
        it."""
        row = store.get_episode_file(conn, file_id)
        episodes = [store.get_episode(conn, i) for i in episode_ids]
        named = sorted(
            (
                naming.NamedEpisode(e["season_number"], e["episode_number"], e["title"])
                for e in episodes
                if e is not None
            ),
            key=lambda e: (e.season, e.number),
        )
        if row is None or len(named) != len(episodes) or len({e.season for e in named}) != 1:
            raise _Leave(GONE if row is None else mixed.NO_EPISODE)
        release = row["release_title"]
        repack = bool(release) and parse_release(release, "tv").revision.is_repack
        found = naming.episode_target(
            other.series["title"],
            named,
            file_quality(row),
            Revision(int(row["revision_real"]), int(row["revision_version"]), is_repack=repack),
            Path(source).suffix,
            folder=other.series["path"],
            season_folder=_season_folder(conn, other.id, named[0].season),
        )
        return found.relative_path.removeprefix(f"{found.folder}/")

    @staticmethod
    def _mounts(conn: sqlite3.Connection, way: _Way) -> None:
        for side, path in ((way.here, way.at), (way.there, way.to)):
            if not _mounted(conn, side.root) or _dropped(conn, side, path):
                if asks := asking.pages(conn).get(side.root):
                    said = f"{asking.words(asks)} The move goes on after that."
                    raise _Wait("asks", said, whole=True)
                raise _Wait(
                    "disk",
                    f"The disk of {side.label} isn’t connected. The move goes on once it is.",
                    whole=True,
                )

    def _nobody_watches(self, conn: sqlite3.Connection, way: _Way, file: sqlite3.Row) -> None:
        """Raises ``_Wait`` while someone may be watching the file, by the rule of an import that is
        to replace it."""
        show = namesakes.load_show(conn, way.here.id)
        held = json.loads(file["to_episodes"])
        if not way.back:
            held = [i for i, _ in json.loads(file["from_episodes"])]
        episodes = [e for i in held if (e := store.get_episode(conn, i)) is not None]
        old = Old(
            title=way.here.series,
            names=() if show is None else (show.title, *show.names),
            places=[(e["season_number"], e["episode_number"]) for e in episodes],
            paths=[way.at],
        )
        # What Plex does not say of one file it says of none: those hours are the whole move's.
        silent = not self._watching.is_told(conn)
        if not silent and _doubted_since(conn, -file["move_id"]) is not None:
            _doubt_since(conn, -file["move_id"], None)
        wait = -file["move_id"] if silent else file["id"]
        watched = self._watching.is_watched(conn, wait, old, at_last=True)
        if watched is None:
            raise _Wait(
                "plex",
                "Plex can’t say who is watching, so nothing is moved now. mediaman asks again.",
                whole=True,
            )
        if watched:
            raise _Wait(
                moves.WATCHED,
                f"Someone may be watching {way.here.label}. The move goes on once they stop.",
            )

    @staticmethod
    def _ready_to_go(conn: sqlite3.Connection, way: _Way, file: sqlite3.Row) -> int:
        """The size of the file to move. It is at its place, or already at its target where a
        power cut took the note of its move and not the move."""
        size = _size(way.at)
        row = store.get_episode_file(conn, file["file_id"])
        if size is not None:
            # Its first copy may still be where it goes back to.
            if os.path.lexists(way.to) and not (way.back and _is_same(way.at, way.to)):
                raise _Leave(mixed.HAS_FILE)
            return size
        there = _size(way.to)
        if (
            not os.path.lexists(way.at)
            and row is not None
            and there is not None
            and there == row["size_bytes"]
        ):
            return there
        Mover._mounts(conn, way)  # its disk may have gone since it was looked at
        raise _Leave(GONE)

    @staticmethod
    def _claim(conn: sqlite3.Connection, way: _Way, file: sqlite3.Row, size: int) -> None:
        """Have the episodes the file is of now let go of it, and note where it goes."""
        file_id = file["file_id"]
        row = store.get_episode_file(conn, file_id)
        was = conn.execute(
            "SELECT id, monitored FROM engine_episodes WHERE file_id = ? ORDER BY id", (file_id,)
        ).fetchall()
        first = [i for i, _ in json.loads(file["from_episodes"])]
        others: list[int] = json.loads(file["to_episodes"])
        here, there = (others, first) if way.back else (first, others)
        if (
            row is None
            or (row["series_id"], row["relative_path"]) != (way.here.id, way.source)
            or {e["id"] for e in was} != set(here)
        ):
            raise _Leave(GONE)
        if not way.back and not namesakes.is_anothers(conn, row):
            raise _Leave(mixed.CLEARED)
        _free(conn, there)
        marks = ", ".join("?" for _ in _OPEN)
        if conn.execute(
            "SELECT 1 FROM engine_import_steps s JOIN engine_grabs g ON g.id = s.grab_id"
            f" WHERE s.step IN ({marks})"
            " AND ((s.old_file_id = ? AND g.kind = 'tv') OR s.target_path IN (?, ?))",
            (*_OPEN, file_id, way.at, way.to),
        ).fetchone():
            raise _Wait(
                "import",
                f"A download of {way.here.label} is being put in its place. The move goes on after"
                " that.",
            )
        held = json.dumps([[e["id"], e["monitored"]] for e in was])
        conn.execute(
            "UPDATE show_move_files SET step = ?, size_bytes = ?, target_path = ?,"
            " from_episodes = ? WHERE id = ?",
            (CLAIMED, size, way.source if way.back else way.target,
             file["from_episodes"] if way.back else held, file["id"]),
        )  # fmt: skip
        # The first show's episodes are not to be searched for by themselves.
        wanted = "monitored" if way.back else "0"
        conn.execute(
            f"UPDATE engine_episodes SET file_id = NULL, monitored = {wanted} WHERE file_id = ?",
            (file_id,),
        )

    def _finish(self, conn: sqlite3.Connection, move: sqlite3.Row, file: sqlite3.Row) -> None:
        """Take a claimed file to its end."""
        try:
            way = self._way(conn, move, file)
        except _Leave:
            # One of the two shows is gone from the library, and the file's row with it.
            logger.warning("a file on its way to %s is of no show any more", move["other"])
            with own_transaction(conn):
                _leave(conn, file, GONE)
            return
        if file["step"] == CLAIMED and os.path.lexists(way.at):
            self._nobody_watches(conn, way, file)  # it may have been claimed before a restart
        # The last thing before anything is written: asking who watches takes a while, and a disk
        # that has gone meanwhile leaves a bare folder that takes what is written to it.
        self._mounts(conn, way)
        if file["step"] == CLAIMED and not self._place(conn, way, file):
            return
        bare = self._bring_along(conn, way, file, patient=file["tries"] < _TRIES_BESIDE)
        self._announce(conn, way)
        with own_transaction(conn):
            conn.execute(
                "UPDATE show_move_files SET step = ?, reason = ?, waiting = NULL, retry_at = NULL"
                # A person may have turned it back meanwhile.
                " WHERE id = ? AND step = ? AND back = ?",
                (MOVED, moves.BESIDE if bare else None, file["id"], RECORDED, file["back"]),
            )

    def _place(self, conn: sqlite3.Connection, way: _Way, file: sqlite3.Row) -> bool:
        """Move a claimed file and record it; False when it stays."""
        row = store.get_episode_file(conn, file["file_id"])
        if row is not None and _plain_file(way.at) and not namesakes.is_as_known(row, way.at):
            _release(conn, way, file, LEFT, CHANGED)
            namesakes.read_again(conn, file["file_id"], way.at)
            return False
        try:
            _make_folder(way.there.root, posixpath.dirname(way.to))
        except OSError as exc:
            _try_later(conn, way, file)
            raise _fault(exc.strerror or "the folder cannot be made") from None
        outcome = self._transfer(way.at, way.to, progress=self._progress)
        if isinstance(outcome, Failed):
            arrived = _size(way.to) == file["size_bytes"]
            if not (outcome.failure is Failure.SOURCE_VANISHED and arrived):
                self._stays(conn, way, file, outcome)
                return False
        # Not in the write transaction, which a disk that hangs would keep from everyone.
        stamp = namesakes.stamp_of(way.to)
        try:
            with own_transaction(conn):
                self._record(conn, way, file, stamp)
        except _Leave as stays:
            # Another file came in for the episode meanwhile.
            _put_back(way)
            _release(conn, way, file, LEFT, stays.reason)
            return False
        return True

    def _progress(self, _done: int, _total: int) -> None:
        if self._should_stop():
            raise _Stopping

    def _stays(
        self, conn: sqlite3.Connection, way: _Way, file: sqlite3.Row, outcome: Failed
    ) -> None:
        """Give a file that was not moved back to its episodes. Raises ``_Wait`` where it may be
        moved later."""
        if outcome.failure in (Failure.TARGET_EXISTS, Failure.NOT_A_FILE, Failure.SOURCE_VANISHED):
            self._mounts(conn, way)  # what cannot be seen now is not gone
            exists = outcome.failure is Failure.TARGET_EXISTS
            _release(conn, way, file, LEFT, mixed.HAS_FILE if exists else GONE)
            return
        _try_later(conn, way, file)
        if outcome.failure is Failure.NO_ROOM:
            raise _Wait(
                "room",
                f"The disk of {way.there.label} has too little room for a file. The move goes on"
                " once there is.",
            )
        logger.warning("%s is not moved yet: %s: %s", way.at, outcome.failure, outcome.detail)
        raise _fault(str(outcome.failure).replace("_", " "))

    @staticmethod
    def _record(conn: sqlite3.Connection, way: _Way, file: sqlite3.Row, stamp: str | None) -> None:
        file_id = file["file_id"]
        if way.back:
            episodes = [(i, wanted) for i, wanted in json.loads(file["from_episodes"])]
            marks = json.loads(file["marks"])
        else:
            episodes = [(i, None) for i in json.loads(file["to_episodes"])]
            # A person's yes took the first show out of the question.
            marks = [way.here.label, None, namesakes.MOVED]
        _free(conn, [i for i, _ in episodes])
        conn.execute(
            "UPDATE engine_episode_files SET series_id = ?, relative_path = ?, size_bytes = ?,"
            " length_stamp = ?, other_show = ?, other_show_state = ?, other_show_why = ?"
            " WHERE id = ?",
            (
                way.there.id,
                way.target,
                file["size_bytes"],
                stamp,
                *marks,
                file_id,
            ),
        )
        for episode, wanted in episodes:
            conn.execute(
                "UPDATE engine_episodes SET file_id = ?, monitored = COALESCE(?, monitored)"
                " WHERE id = ?",
                (file_id, wanted, episode),
            )
            # A season that was deleted has a file again; nothing else of it is wanted for that.
            conn.execute(_EVICTED_NO_MORE, (episode,))
        conn.execute("UPDATE show_move_files SET step = ? WHERE id = ?", (RECORDED, file["id"]))

    def _bring_along(
        self, conn: sqlite3.Connection, way: _Way, file: sqlite3.Row, *, patient: bool
    ) -> bool:
        """Move after the file what lies beside it, and delete what a copy left at the old place.
        Whether something beside it stays, as it could not be moved: not while it is *patient*,
        which raises ``_Wait`` to try again."""
        if conn.execute(
            "SELECT 1 FROM engine_episode_files WHERE series_id = ? AND relative_path = ?",
            (way.here.id, way.source),
        ).fetchone():
            return False  # another file has come to its place since
        try:
            beside = _beside(way.at)
        except FileNotFoundError:
            self._mounts(conn, way)
            beside = []
        except OSError as exc:
            raise _fault(exc.strerror or "its folder cannot be read") from None
        stays = ""
        for old in beside:
            stem = len(posixpath.splitext(posixpath.basename(way.at))[0])
            new = posixpath.splitext(way.to)[0] + posixpath.basename(old)[stem:]
            outcome = self._transfer(old, new, progress=self._progress)
            if not isinstance(outcome, Failed):
                _drop_copied(conn, old, new)
            elif outcome.failure is not Failure.TARGET_EXISTS:
                logger.warning("%s is not moved: %s", old, outcome.detail)
                stays = str(outcome.failure).replace("_", " ")
        if os.path.lexists(way.at):
            # A copy takes minutes, in which someone may have begun to watch the first one.
            self._nobody_watches(conn, way, file)
            _drop_copied(conn, way.at, way.to)
        self._mounts(conn, way)  # a first copy that cannot be seen now is still there
        if stays and patient:
            raise _Wait(
                "trailing",
                f"Subtitles or pictures can’t follow yet: {stays}. mediaman tries again.",
            )
        return bool(stays)

    def _announce(self, conn: sqlite3.Connection, way: _Way) -> None:
        """Have Plex scan the two folders, and the library sync read both shows again."""
        for path in (way.to, way.at):
            self._request_scan(posixpath.dirname(path))
        try:
            with own_transaction(conn):
                for side in (way.there, way.here):
                    row = side.series
                    mark_replaced(
                        conn, show=True, tmdb_id=row["tmdb_id"], tvdb_id=row["tvdb_id"],
                        library_id=row["plex_library_id"],
                    )  # fmt: skip
        except (sqlite3.Error, ValueError) as exc:
            # The file is recorded already; the daily full walk reads it.
            logger.warning("library re-read after a move not marked: %s", exc)


def load_move(conn: sqlite3.Connection, move_id: int) -> sqlite3.Row:
    row = moves.load(conn, move_id)
    assert row is not None  # moves are never deleted
    return row


def _file(conn: sqlite3.Connection, row_id: int) -> sqlite3.Row:
    row: sqlite3.Row = conn.execute(
        "SELECT * FROM show_move_files WHERE id = ?", (row_id,)
    ).fetchone()
    return row


def _series_of(conn: sqlite3.Connection, tmdb_id: int) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM engine_series WHERE tmdb_id = ?", (tmdb_id,)
    ).fetchone()
    return row


def would_refuse(
    conn: sqlite3.Connection, series_id: int, goes: Mapping[int, frozenset[tuple[int, int]]]
) -> dict[int, str]:
    """Why a move would leave each of *goes*, by file id, where it is, for what lies in the folder
    of the show *series_id* that takes them; empty where nothing is in the way, or where the disk
    of that folder cannot say."""
    other = _side(conn, series_id)
    if other is None or presence.library_away(conn, "tv", series_id) is not None:
        return {}
    at = _episodes_at(conn, series_id)
    refused, targets = {}, {}
    for file_id, places in goes.items():
        row = store.get_episode_file(conn, file_id)
        if row is None:
            continue
        episodes = [at[place] for place in sorted(places)]
        try:
            target = Mover._target(conn, other, file_id, episodes, row["relative_path"])
        except _Leave as stays:
            refused[file_id] = stays.reason
            continue
        targets[file_id] = posixpath.join(other.folder, target)
    found = _places.read(
        other.folder, lambda _folder: frozenset(p for p in targets.values() if os.path.lexists(p))
    )
    taken = [file_id for file_id, path in targets.items() if path in (found or ())]
    return {**refused, **dict.fromkeys(taken, mixed.HAS_FILE)}


def _episodes_at(conn: sqlite3.Connection, series_id: int) -> dict[tuple[int, int], int]:
    """The show's episodes by their numbers."""
    # A number the source dropped and gave again: the episode it lists now wins.
    listed = sorted(
        store.list_episodes(conn, series_id), key=lambda e: e["gone_from_source_at"] is None
    )
    return {(e["season_number"], e["episode_number"]): e["id"] for e in listed}


def _side(conn: sqlite3.Connection, series_id: int | None) -> _Side | None:
    series = None if series_id is None else store.get_series(conn, series_id)
    folder = None if series is None else store.get_title_path(conn, "series", series["id"])
    if series is None or folder is None:
        return None
    root = conn.execute(
        "SELECT path FROM engine_root_folders WHERE id = ?", (series["root_folder_id"],)
    ).fetchone()
    return _Side(series, root["path"], folder)


def _dropped(conn: sqlite3.Connection, side: _Side, path: str) -> bool:
    """Whether the show's folder, or a season's, is a disk of its own that is away: it is empty or
    missing, and files are on record in it."""
    folder = unavailable_folder(path, [side.root])
    if folder is None:
        return False
    if os.path.lexists(path):
        return False
    inside = os.path.realpath(folder) + "/"
    return any(
        os.path.realpath(posixpath.join(side.folder, row["relative_path"])).startswith(inside)
        for row in conn.execute(
            "SELECT DISTINCT f.relative_path FROM engine_episode_files f JOIN engine_episodes e"
            " ON e.file_id = f.id WHERE f.series_id = ?",
            (side.id,),
        )
    )


def _doubted_since(conn: sqlite3.Connection, wait: int) -> str | None:
    """Since when a file waits in doubt, or with the id of a move below zero all of its do."""
    table = "show_move_files" if wait > 0 else "show_moves"
    row = conn.execute(f"SELECT doubted_since FROM {table} WHERE id = ?", (abs(wait),)).fetchone()
    since: str | None = row["doubted_since"]
    return since


def _doubt_since(conn: sqlite3.Connection, wait: int, since: str | None) -> None:
    table = "show_move_files" if wait > 0 else "show_moves"
    with own_transaction(conn):
        conn.execute(f"UPDATE {table} SET doubted_since = ? WHERE id = ?", (since, abs(wait)))


def _free(conn: sqlite3.Connection, episodes: Collection[int]) -> None:
    """Raises ``_Leave`` unless every one of *episodes* is there and has no file."""
    for episode in episodes:
        row = store.get_episode(conn, episode)
        if row is None:
            raise _Leave(mixed.NO_EPISODE)
        if row["file_id"] is not None:
            raise _Leave(mixed.HAS_FILE)


def _leave(conn: sqlite3.Connection, file: sqlite3.Row, reason: str) -> None:
    conn.execute(
        "UPDATE show_move_files SET step = ?, reason = ? WHERE id = ?", (LEFT, reason, file["id"])
    )


def _release(
    conn: sqlite3.Connection, way: _Way, file: sqlite3.Row, step: str, reason: str | None = None
) -> None:
    """Give a claimed file back to the episodes that let go of it."""
    held = json.loads(file["to_episodes"] if way.back else file["from_episodes"])
    episodes = [(i, None) for i in held] if way.back else held
    with own_transaction(conn):
        conn.executemany(
            "UPDATE engine_episodes SET file_id = ?, monitored = COALESCE(?, monitored)"
            " WHERE id = ? AND file_id IS NULL AND NOT EXISTS (SELECT 1 FROM engine_seasons n"
            " WHERE n.series_id = engine_episodes.series_id AND n.evicted_at IS NOT NULL"
            " AND n.season_number = engine_episodes.season_number)",
            [(file["file_id"], wanted, episode) for episode, wanted in episodes],
        )
        # Its season was deleted meanwhile, and the file with it, as far as mediaman goes.
        with contextlib.suppress(ValueError):
            store.remove_file(conn, "episode", file["file_id"])
        conn.execute(
            "UPDATE show_move_files SET step = ?, reason = ? WHERE id = ?",
            (step, reason, file["id"]),
        )


def _try_later(conn: sqlite3.Connection, way: _Way, file: sqlite3.Row) -> None:
    """Give a claimed file back until it can be moved, where it is surely at its old place alone:
    a copy on a disk that cannot be seen now would be taken for another file later."""
    if _size(way.at) is not None and _mounted(conn, way.there.root) and not os.path.lexists(way.to):
        _release(conn, way, file, PLANNED)


def _is_same(one: str, other: str) -> bool:
    try:
        return _plain_file(one) and _plain_file(other) and same_content(one, other)
    except OSError:
        return False


def _may_leave(way: _Way) -> None:
    """Raises ``_Wait`` where mediaman may not delete from the file's folder: copied to another
    disk, the show would have it twice."""
    folder = posixpath.dirname(way.at)
    try:
        held = os.stat(folder)
        # In such a folder only the owner of a file, or of the folder, deletes it.
        sticky = held.st_mode & stat.S_ISVTX and os.geteuid() not in (
            0,
            held.st_uid,
            os.lstat(way.at).st_uid,
        )
    except OSError:
        return  # it is moved already
    if sticky or not os.access(folder, os.W_OK | os.X_OK):
        raise _fault("mediaman may not delete from its folder")


def _beside(video: str) -> list[str]:
    """What belongs to the *video*: the files named by it, with a dot or a dash after its name, as
    its subtitles, notes and pictures are. None that is of a longer name's video, nor any where
    another video has the same name."""
    folder, name = posixpath.split(video)
    stem = posixpath.splitext(name)[0]
    with os.scandir(folder) as entries:
        names = [e.name for e in entries if e.name != name and e.is_file(follow_symlinks=False)]
    videos = {n for n in names if posixpath.splitext(n)[1].lower() in VIDEO_EXTENSIONS}
    stems = {posixpath.splitext(n)[0] for n in videos}
    if stem in stems:
        return []

    def owner(n: str) -> str:
        return max(
            (s for s in {*stems, stem} if n.startswith((f"{s}.", f"{s}-"))), key=len, default=""
        )

    return [posixpath.join(folder, n) for n in names if n not in videos and owner(n) == stem]


def _put_back(way: _Way) -> None:
    """Undo what ``_place`` did on the disks. Raises ``_Wait`` where that cannot be done now."""
    try:
        if not os.path.lexists(way.at):
            rename_new(way.to, way.at)
        elif _plain_file(way.to) and same_content(way.at, way.to):
            os.unlink(way.to)
    except OSError as exc:
        raise _fault(exc.strerror or "it cannot be put back") from None


def _make_folder(root: str, folder: str) -> None:
    """Make *folder* below the library folder *root*, which was seen there. Where its disk went
    away meanwhile nothing stays made on the disk under it, which would pass for the library."""
    was = os.stat(root)
    made: list[str] = []
    below = posixpath.relpath(folder, root).split("/")
    for depth in range(len(below)):
        at = posixpath.join(root, *below[: depth + 1])
        if not os.path.isdir(at):
            os.mkdir(at)
            made.append(at)
    if not os.path.samestat(was, os.stat(root)):
        for at in reversed(made):
            os.rmdir(at)
        raise OSError(errno.ENODEV, "the disk went away")


def _drop_copied(conn: sqlite3.Connection, old: str, new: str) -> None:
    """Delete the file at *old* where the one at *new* was copied from it."""
    try:
        if not os.path.lexists(old):
            return
        if not _plain_file(new):
            raise _fault("the copy cannot be read")
        if os.path.samefile(old, new) or not (_plain_file(old) and same_content(old, new)):
            return
        # A power cut must not find the one gone and the other not written.
        sync_placed(new)
        note_removal(conn, old, os.path.getsize(old))
        os.unlink(old)
    except OSError as exc:
        raise _fault(exc.strerror or "its first copy cannot be deleted") from None


def _fault(why: str) -> _Wait:
    return _Wait(
        "fault", f"It can’t be moved now: {why[:1].lower()}{why[1:]}. mediaman tries again."
    )
