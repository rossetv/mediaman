"""No title goes for a byte a download has already written, or will never write: passes over real
files, with free space read from what those files take up."""

from __future__ import annotations

import json
import os
import random
import shutil
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from mediaman.domain.downloads.queue.from_engine import engine_queue
from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import NO_ROOM as DISK_FULL
from mediaman.domain.engine.api import TitleKey, UnknownDownload, Way
from mediaman.domain.engine.clients.base import (
    ClientCategory,
    DownloadJob,
    DownloadRefusedError,
    JobStatus,
)
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state, specs
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.failures import DELETED_BY_HAND, UNREAD_RUNTIME
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.importing.run import NOT_PLACED, Importer
from mediaman.domain.engine.importing.watcher import (
    MISSING,
    NOT_FINISHED,
    REMOVED_BEFORE_IMPORT,
)
from mediaman.domain.engine.indexers.newznab import NewznabItem, NewznabNotNzbError
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import namesakes, presence, store
from mediaman.domain.engine.live import reads, unwritten
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.engine.search import space, wishes
from mediaman.domain.engine.search.runner import SearchRunner
from mediaman.domain.eviction import forecast, removed, run
from mediaman.domain.eviction.config import EvictionConfig
from mediaman.domain.eviction.copies import CopyResult
from mediaman.domain.eviction.disks import NO_ANSWER, LibraryDisk
from mediaman.domain.eviction.playing import PlayingNow
from mediaman.domain.eviction.removed import WAITS_FOR
from mediaman.domain.library.scanner import deletions, removal
from mediaman.domain.library.scanner.repository.scheduled_actions import schedule_eviction
from mediaman.platform.db import open_thread_connection
from mediaman.platform.storage import disk_reads
from mediaman.platform.storage.deletion import delete_tracked_files
from tests.helpers.factories import insert_media_item, insert_settings
from tests.helpers.mountinfo import container_mounts

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
# Stands for a gigabyte: every file is a few of these, written for real.
UNIT = 64 * 1024
KEEP = 2
PART = ".mediaman-part-abcd1234"
NO_ROOM = "no_room: 9 bytes needed, 1 free"


class _Engine(FakeEngine):
    """The engine's own reads of what lands and what is left of it; the rest is a stand-in."""

    world: World

    def landing_by_disk(self):
        return reads.landing_by_disk(self.world.conn)

    def folders(self):
        w = self.world
        return w.client and unwritten.read_client(w.client, PathMapper([]), w.roots)

    def still_to_write(self):
        client = self.folders()
        w = self.world
        return unwritten.still_to_write(w.conn, w.jobs, lambda: client, PathMapper([]), w.now)

    def way_in(self, root, kind):
        w = self.world
        return unwritten.way_in(w.conn, self.folders(), PathMapper([]), root, "mm-movies")

    def temp_room(self):
        return unwritten.temp_room(self.folders(), self.world.jobs)

    def take_back(self, ref):
        return allowance.take_back(self.world.conn, ref, self.world.now)

    def taken_out(self, ref):
        stopped = self.world.conn.execute(
            "SELECT 1 FROM engine_grabs WHERE tracking_id = ? AND state IN ('cancelled', 'failed')",
            (ref,),
        ).fetchone()
        return self.world.taken_out.get(ref, "not yet" if stopped else "gone")

    def wishes(self):
        return wishes.claims(self.world.conn, self.world.now, self.world.may_fetch)


class _Client:
    """The download client's settings. *hidden* is the disk of an InterDir mediaman cannot see,
    which a new client tells of and an old one, *tells* False, does not."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.dests = {"mm-movies": world.inside, "mm-films": world.outside}
        self.inter = ""
        self.hidden: Path | None = None
        self.tells = True

    def categories(self):
        return [ClientCategory(name, str(path)) for name, path in self.dests.items()]

    def inter_dir(self):
        return self.inter

    def inter_disk(self):
        return self.world.usage(str(self.hidden)) if self.hidden and self.tells else None


class World:
    """A library disk, *library*, of which *beside* is a second mount; another library disk,
    *second*; and a fast disk that holds no library."""

    def __init__(self, conn, base: Path) -> None:
        self._conn, self._others = conn, threading.local()
        self._path = conn.execute("PRAGMA database_list").fetchone()[2]
        self.library, self.beside = base / "media", base / "beside"
        self.second, self.fast = base / "second", base / "fast"
        self.disks = {
            self.library: (self.library, self.beside),
            self.second: (self.second,),
            self.fast: (self.fast,),
        }
        self.inside = self.library / ".mediaman-incoming" / "mm-movies"
        self.outside = self.fast / "mm-films"
        for folder in (self.inside, self.outside, self.beside, self.second):
            folder.mkdir(parents=True)
        for library in (self.library, self.second):
            (library / "keep.txt").write_text("x")
        self.client: _Client | None = _Client(self)
        self.jobs: dict[str, DownloadJob] = {}
        self.engine = _Engine(now=NOW)
        self.engine.world = self
        self.roots = [str(self.library), str(self.second)]
        self.root = {
            library: store.add_root_folder(conn, "movie", str(library), ISO)
            for library in (self.library, self.second)
        }
        self.capacity = dict.fromkeys(self.disks, 10**6 * UNIT)
        #: Bytes of files gone from a disk whose space is not back yet.
        self.ghosts = dict.fromkeys(self.disks, 0)
        self.titles = 0
        self.playing: frozenset[str] = frozenset()
        #: The libraries Plex lists.
        self.plex = {"1": "movie", "2": "movie"}
        self.now = NOW
        self.downloads: dict[str, int] = {}
        #: What became of the client's job of each download that is over, where that is known.
        self.taken_out: dict[str, str] = {}
        #: Whether the grabber would ask any of these indexers for a release of a title now.
        self.may_fetch = lambda unit, indexers: True

    @property
    def conn(self) -> sqlite3.Connection:
        """The database, on another thread by a connection of its own, as ``get_db`` gives it."""
        if threading.current_thread() is threading.main_thread():
            return self._conn
        if not hasattr(self._others, "conn"):
            self._others.conn = open_thread_connection(self._path)
        return self._others.conn

    def disk_of(self, path) -> Path:
        path = str(path)
        return next(
            disk
            for disk, folders in self.disks.items()
            if any(f"{path}/".startswith(f"{folder}/") for folder in folders)
        )

    def used(self, disk: Path) -> int:
        found = self.ghosts[disk]
        for top in self.disks[disk]:
            for folder, _, files in os.walk(top):
                found += sum(os.lstat(os.path.join(folder, f)).st_blocks * 512 for f in files)
        return found

    def free(self, path="") -> int:
        disk = self.disk_of(path or self.library)
        return self.capacity[disk] - self.used(disk)

    def usage(self, path: str) -> tuple[int, int]:
        """A reading that tells the disks apart, which is all it is for."""
        return 10**12, 10**10 * list(self.disks).index(self.disk_of(path))

    def set_free(self, units: int, disk: Path | None = None) -> None:
        disk = disk or self.library
        self.capacity[disk] = self.used(disk) + units * UNIT

    def library_disk(self, library: Path) -> LibraryDisk:
        number = str(1 + self.roots.index(str(library)))
        folders = (str(library),)
        return LibraryDisk(str(library), (number,), folders, 10**12, self.free(library), True)

    def title(self, units: int = 1, library: Path | None = None) -> Path:
        library = library or self.library
        self.titles += 1
        n = self.titles
        path = library / f"Old {n}" / "film.mkv"
        write(path, units)
        insert_media_item(
            self.conn,
            id=f"old{n}",
            plex_rating_key=f"old{n}",
            plex_library_id=1 + self.roots.index(str(library)),
            title=f"Old {n}",
            added_at=(NOW - timedelta(days=900 - n)).isoformat(),
            file_path=str(path),
            file_size_bytes=units * UNIT,
        )
        self.engine.know_movie(n, f"Old {n}", year=2020)
        self.engine.add_title(TitleKey("movie", n))
        self.conn.execute(
            "UPDATE media_items SET tmdb_id = ?, tracked_files = ? WHERE id = ?",
            (n, json.dumps([{"path": str(path), "size": units * UNIT}]), f"old{n}"),
        )
        self.conn.commit()
        return path

    def half_evicted(self, units: int) -> None:
        """A title of which an eviction removed all but a last file, whose space is not back
        yet, and which plays now."""
        path = self.title(units)
        kept = path.with_name("extra.mkv")
        write(kept, 1)
        gone = f"old{self.titles}"
        schedule_eviction(self.conn, gone, "for:Something", self.now.isoformat())
        files = [{"path": str(p), "size": n * UNIT} for p, n in ((path, units), (kept, 1))]
        self.conn.execute(
            "UPDATE media_items SET tracked_files = ? WHERE id = ?", (json.dumps(files), gone)
        )
        self.conn.execute(
            "UPDATE scheduled_actions SET removed_files = ? WHERE media_item_id = ?",
            (json.dumps({"paths": [str(path)], "bytes": units * UNIT}), gone),
        )
        removed.note_removal(self.conn, str(path), units * UNIT)
        path.unlink()
        self.ghosts[self.library] += units * UNIT
        self.playing |= {gone}

    def download(
        self,
        ref: str,
        units: int,
        *,
        copied: bool = False,
        library: Path | None = None,
        category: str = "",
        got: int = 0,
    ) -> int:
        """A download of *units* the client has begun and has *got* so many of; *copied* is one
        it finishes on the fast disk."""
        conn = self.conn
        number = 1000 + conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0]
        movie = store.add_movie(conn, tmdb_id=number, title=ref, now=ISO)
        store.set_title_path(conn, "movie", movie, self.root[library or self.library], ref)
        grab = state.begin_grab(
            conn, tracking_id=ref, kind="movie", title_id=movie, movie_id=movie,
            release_title=f"{ref}.1080p-GRP", origin="press", now=ISO, size_bytes=units * UNIT,
        )  # fmt: skip
        return self._listed(
            ref, grab, units, category or ("mm-films" if copied else "mm-movies"), got
        )

    def has_file(self, ref: str, units: int, name: str = "old.mkv") -> Path:
        """The film of the download *ref* has a file already, which that download replaces."""
        ((film,),) = self.conn.execute(
            "SELECT title_id FROM engine_grabs WHERE tracking_id = ?", (ref,)
        ).fetchall()
        store.record_movie_file(self.conn, film, name, ISO, size_bytes=units * UNIT)
        return self.listed(self.library / ref / name, units)

    def listed(self, path: Path, units: int) -> Path:
        """A file in the library, of a title too new to go."""
        write(path, units)
        insert_media_item(
            self.conn, id=path.name, plex_rating_key=path.name, plex_library_id=1,
            title=path.name, added_at=self.now.isoformat(), file_path=str(path),
            file_size_bytes=units * UNIT,
        )  # fmt: skip
        self.conn.commit()
        return path

    def sent(self, ref: str, film: int, size: int) -> None:
        """The film's release *OFFERED* goes to the client."""
        grab = state.begin_grab(
            self.conn, tracking_id=ref, kind="movie", title_id=film, movie_id=film,
            release_title=OFFERED, origin="press", now=ISO, size_bytes=size,
        )  # fmt: skip
        self._listed(ref, grab, size // UNIT, "mm-movies", 0, name=OFFERED)

    def _listed(
        self, ref: str, grab: int, units: int, category: str, got: int, name: str = ""
    ) -> int:
        self.downloads[ref] = grab
        self.jobs[ref] = DownloadJob(
            client_id=str(grab), tracking_id=ref, name=name or f"{ref}.1080p-GRP",
            status=JobStatus.DOWNLOADING, category=category,
            total_bytes=units * UNIT, remaining_bytes=(units - got) * UNIT, in_history=False,
        )  # fmt: skip
        self.to(ref, "downloading")
        return grab

    def to(self, ref: str, where: str, error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE engine_grabs SET state = ?, last_error = ? WHERE tracking_id = ?",
            (where, error, ref),
        )
        self.conn.commit()
        if where not in ("queued", "downloading"):
            self.jobs.pop(ref, None)

    def folder(self, ref: str) -> Path:
        return self.inside / f"{ref}.1080p-GRP"

    def imports(
        self,
        ref: str,
        sizes: list[int],
        *,
        error: str | None = None,
        into: Path | None = None,
        came: Path | None = None,
    ) -> list[Path]:
        """*ref* has finished on the fast disk, or in the folder it *came* to, a file of each of
        *sizes*; its import, planned, has them all to copy, *into* a folder. Returns where they
        go."""
        targets = []
        for n, units in enumerate(sizes):
            source = (came or self.outside) / f"{ref}.1080p-GRP" / f"{n}.mkv"
            write(source, units)
            targets.append((into or self.library / ref) / f"{ref} {n}.mkv")
            targets[-1].parent.mkdir(exist_ok=True)
            self.conn.execute(
                "INSERT INTO engine_import_steps (grab_id, source_path, target_path, step, error,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (self.downloads[ref], str(source), str(targets[-1]),
                 "failed" if error else "transferring", error, ISO),
            )  # fmt: skip
        self.to(ref, "held" if error else "importing", error)
        return targets

    def evicts(self, library: Path | None = None) -> int:
        """The units one pass evicts from the disk of *library*."""
        key = str(library or self.library)
        before = self._evicted(key)
        self.run_pass()
        return self._evicted(key) - before

    def run_pass(self) -> None:
        run._last_in_full = None
        assert run.run_eviction(
            self.conn,
            "secret",
            now=self.now,
            read_sessions=lambda: [],
            read_libraries=lambda: self.plex,
        )

    def _evicted(self, key: str) -> int:
        (found,) = self.conn.execute(
            "SELECT COALESCE(SUM(evicted_bytes), 0) FROM eviction_days WHERE disk_key = ?", (key,)
        ).fetchone()
        return found // UNIT

    def notice(self, key: str):
        return self.conn.execute(
            "SELECT kind, detail, need_bytes FROM eviction_notices WHERE disk_key = ?", (key,)
        ).fetchone()


def tracks(conn, media_id: str, *files: Path) -> None:
    """Plex lists *files* for the title."""
    held = [{"path": str(path), "size": path.stat().st_size} for path in files]
    conn.execute(
        "UPDATE media_items SET tracked_files = ?, file_size_bytes = ? WHERE id = ?",
        (json.dumps(held), sum(one["size"] for one in held), media_id),
    )
    conn.commit()


def keep_forever(conn, media_id: str) -> None:
    conn.execute(
        "INSERT INTO scheduled_actions (media_item_id, action, scheduled_at, token_used)"
        " VALUES (?, 'protected_forever', ?, 1)",
        (media_id, ISO),
    )
    conn.commit()


def forget_the_process() -> None:
    """What mediaman holds in memory is gone, as after a restart."""
    run._unanswered.clear()
    run._last_in_full = run._turned_down = None


def write(path: Path, units: int) -> None:
    """*units* more in the file at *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as out:
        out.write(b"x" * (units * UNIT))


@pytest.fixture
def world(conn, tmp_path, monkeypatch):
    base = container_mounts(
        monkeypatch,
        tmp_path,
        "31 20 0:52 / {base}/media rw - ext4 /dev/one rw",
        "32 20 0:52 /beside {base}/beside rw - ext4 /dev/one rw",
        "33 20 0:53 / {base}/second rw - ext4 /dev/two rw",
        "34 20 0:54 / {base}/fast rw - ext4 /dev/three rw",
    )
    found = World(conn, Path(base))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", ":".join(found.roots))
    monkeypatch.setattr(current, "_published", [found.engine])
    monkeypatch.setattr(run, "_last_in_full", None)
    monkeypatch.setattr(run, "_turned_down", None)
    monkeypatch.setattr(removed, "now_utc", lambda: found.now)
    monkeypatch.setattr(run, "GB", UNIT)
    monkeypatch.setattr(allowance, "GB", UNIT)
    monkeypatch.setattr(allowance, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(forecast, "library_disks", lambda conn: run.library_disks(conn))
    monkeypatch.setattr(run, "_SLACK", 0)
    monkeypatch.setattr(run, "_free_now", found.free)
    monkeypatch.setattr(unwritten, "ROOM_MARGIN", UNIT)
    monkeypatch.setattr(unwritten, "_usage", found.usage)
    monkeypatch.setattr(
        run, "playing_now", lambda conn, read: PlayingNow(found.playing, frozenset(), True)
    )
    monkeypatch.setattr(
        run,
        "library_disks",
        lambda conn: [found.library_disk(path) for path in (found.library, found.second)],
    )
    insert_settings(
        conn,
        plex_libraries='["1", "2"]',
        keep_free_gb=str(KEEP),
        eviction_mode="on",
        evict_only_recoverable="false",
        daily_limit_on="false",
    )
    return found


def test_a_download_cancelled_before_it_wrote_anything_costs_the_next_one_nothing(world):
    for _ in range(20):
        world.title()
    world.set_free(KEEP + 20)
    world.download("Amber", 10)
    world.download("Birch", 10)
    assert world.evicts() == 0
    write(world.folder("Amber") / "_unpack" / "film.mkv", 5)
    world.to("Birch", "cancelled")
    world.download("Cedar", 12)

    # 15 are free beyond what is kept, for the 5 left of Amber and the 12 of Cedar.
    assert world.evicts() == 2
    assert world.evicts() == 0


def test_what_a_download_writes_while_a_pass_runs_is_not_made_room_for_again(world, monkeypatch):
    for _ in range(20):
        world.title(2)
    world.set_free(KEEP + 2)
    world.download("Amber", 10)
    evict = run._Pass.evict

    def writing(self, *asked):
        write(world.folder("Amber") / "film.mkv", 1)
        return evict(self, *asked)

    monkeypatch.setattr(run._Pass, "evict", writing)

    assert world.evicts() == 8
    assert world.evicts() == 0


def test_a_download_cancelled_while_a_title_is_checked_costs_no_title(world, monkeypatch):
    world.title()
    world.title()
    world.set_free(KEEP)
    world.download("Amber", 2)
    playing = run._Pass.playing

    def cancelling(self):
        world.to("Amber", "cancelled")
        return playing(self)

    monkeypatch.setattr(run._Pass, "playing", cancelling)

    assert world.evicts() == 0


def test_space_freed_elsewhere_does_not_hide_what_a_download_wrote(world):
    for _ in range(20):
        world.title()
    other = world.library / "other.bin"
    write(other, 8)
    world.set_free(KEEP + 10)
    world.download("Amber", 10)
    assert world.evicts() == 0
    write(world.folder("Amber") / "film.mkv", 8)
    other.unlink()
    world.download("Birch", 12)

    # 10 are free beyond what is kept, for the 2 left of Amber and the 12 of Birch.
    assert world.evicts() == 4


def test_a_pack_short_of_room_part_way_is_made_room_for_its_other_files_alone(world):
    for _ in range(20):
        world.title()
    world.download("Amber", 8, copied=True)
    placed, *_ = world.imports("Amber", [3, 3, 2], error=NO_ROOM)
    write(placed, 3)
    world.set_free(KEEP + 1)

    assert world.evicts() == 4
    assert world.evicts() == 0


@pytest.mark.parametrize("copied", [False, True], ids=["by the client", "by the import"])
def test_a_restart_with_a_download_part_written_evicts_nothing_for_it(world, copied):
    for _ in range(10):
        world.title()
    world.set_free(KEEP + 10)
    world.download("Amber", 10, copied=copied)
    if copied:
        (target,) = world.imports("Amber", [10])
        write(target.parent / PART, 7)
    else:
        write(world.folder("Amber") / "_unpack" / "film.mkv", 7)

    # Nothing of an earlier pass is known: this is the process's first.
    assert world.evicts() == 0


def test_files_that_come_and_go_do_not_pass_for_the_space_of_what_went(world, monkeypatch):
    for _ in range(10):
        world.title(2)
    world.set_free(KEEP - 1)
    other = world.library / "scratch.bin"
    evict = run._Pass.evict

    def held_open(self, candidate, detail, disk):
        freed = evict(self, candidate, detail, disk)
        world.ghosts[world.library] += freed or 0
        return freed

    monkeypatch.setattr(run._Pass, "evict", held_open)
    for minute in range(60):
        other.unlink(missing_ok=True)
        if minute % 2 == 0:
            write(other, 1)
        world.run_pass()
        world.now += timedelta(minutes=1)

    assert sum(path.exists() for path in world.library.glob("Old */film.mkv")) == 9
    assert world.notice(str(world.library))[0] == "stopped"


def test_a_half_done_eviction_on_a_hung_disk_holds_up_no_other(world, monkeypatch):
    world.title()
    world.title(1, world.second)
    schedule_eviction(world.conn, f"old{world.titles}", "for:x", ISO)
    world.conn.execute(
        "UPDATE scheduled_actions SET removed_files = ?", (json.dumps({"paths": [], "bytes": 0}),)
    )
    world.conn.commit()
    world.set_free(KEEP - 1)
    dead = replace(world.library_disk(world.second), trusted=False, reason=NO_ANSWER)
    monkeypatch.setattr(run, "library_disks", lambda c: [world.library_disk(world.library), dead])
    touched = []
    lexists = os.path.lexists

    def hung(path):
        if str(path).startswith(f"{world.second}/Old"):
            touched.append(path)
        return lexists(path)

    monkeypatch.setattr(os.path, "lexists", hung)

    assert world.evicts() == 1
    assert touched == []


def test_a_download_the_days_limit_holds_has_its_titles_looked_for_now_and_then(world, monkeypatch):
    for _ in range(6):
        world.title(3)
    world.download("Amber", 12)
    world.set_free(KEEP)
    monkeypatch.setattr(
        run, "read_eviction_config", lambda conn: EvictionConfig("on", KEEP, 8, True, True)
    )
    monkeypatch.setattr(run, "left_today", lambda *a: 5 * UNIT)
    monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
    asked = []
    monkeypatch.setattr(
        run, "check_now", lambda conn, title: asked.append(title) or CopyResult(True)
    )
    for minute in range(10):
        run.run_eviction(
            world.conn, "secret", now=NOW + timedelta(minutes=minute),
            read_sessions=lambda: [], read_libraries=lambda: world.plex,
        )  # fmt: skip

    assert len(asked) == 4
    assert world.notice(str(world.library))[0] == "limit"


def test_the_part_a_killed_copy_left_is_removed_at_start_so_its_room_is_not_made_twice(world):
    for _ in range(10):
        world.title()
    world.set_free(KEEP + 10)
    world.download("Amber", 10, copied=True)
    (target,) = world.imports("Amber", [10])
    write(target.parent / PART, 7)

    Importer(lambda: world.conn, clock=lambda: ISO).sweep_copies()

    assert not (target.parent / PART).exists()
    # Its space may be late, as that of any file.
    world.ghosts[world.library] += 7 * UNIT
    assert world.evicts() == 0
    world.ghosts[world.library] = 0
    assert world.evicts() == 0
    write(target.parent / ".mediaman-part-efgh5678", 7)
    assert world.evicts() == 0


def test_a_download_whose_video_cannot_be_placed_is_made_no_room_for(world):
    world.title()
    world.set_free(KEEP)
    world.download("Amber", 10)
    world.download("Birch", 10, copied=True)
    for ref in ("Amber", "Birch"):
        world.to(ref, "held", f"{NOT_PLACED}: film.mkv")

    assert world.evicts() == 0
    assert world.notice(str(world.library)) is None


def test_nothing_goes_for_a_download_the_client_says_nothing_of_and_an_admin_is_told(world):
    world.title()
    world.set_free(KEEP)
    world.download("Amber", 10)
    world.client = None

    assert world.evicts() == 0
    kind, detail, _ = world.notice(run.CANNOT_TELL_KEY)
    assert kind == "cannot_tell" and detail.startswith("Amber: ")


def test_a_download_removed_from_the_client_with_no_files_left_claims_nothing(world):
    for _ in range(10):
        world.title()
    world.set_free(KEEP)
    world.download("Amber", 5)
    world.download("Birch", 5)
    world.to("Amber", "held", MISSING)
    world.to("Birch", "held", REMOVED_BEFORE_IMPORT)

    assert world.evicts() == 0

    world.download("Cedar", 5)
    world.to("Cedar", "held", MISSING)
    world.jobs["Cedar"] = _listed_again(world, "Cedar", 5)
    assert world.evicts() == 5


def _listed_again(world, ref, units):
    return DownloadJob(
        client_id="1", tracking_id=ref, name=f"{ref}.1080p-GRP", status=JobStatus.DOWNLOADING,
        category="mm-movies", total_bytes=units * UNIT, remaining_bytes=units * UNIT,
        in_history=False,
    )  # fmt: skip


def test_what_is_copied_into_a_folder_two_imports_share_is_all_taken_off(world):
    for _ in range(20):
        world.title()
    shared = world.library / "Season 1"
    world.set_free(KEEP + 11)
    world.download("Amber", 1, copied=True)
    world.download("Birch", 10, copied=True)
    world.imports("Amber", [1], into=shared)
    world.imports("Birch", [10], into=shared)
    write(shared / PART, 9)

    # 2 are free beyond what is kept, for the 1 of Amber and the 1 left of Birch.
    assert world.evicts() == 0


@pytest.mark.parametrize("seen", ["seen", "told by the client", "not told"])
def test_a_download_under_way_on_the_librarys_own_disk_is_made_room_for_once(world, seen):
    for _ in range(20):
        world.title()
    world.set_free(KEEP + 10)
    client = world.client
    client.inter = str(world.library / ".inter") if seen == "seen" else "/not/here"
    client.hidden, client.tells = world.library, seen != "not told"
    world.download("Amber", 10, got=8)
    under_way = world.library / ".inter" / f"Amber.1080p-GRP.#{world.downloads['Amber']}"
    write(under_way / "film.mkv", 8)

    assert world.evicts() == 0
    told = world.notice(run.CANNOT_TELL_KEY)
    assert (told is None) is (seen == "seen")


def test_archives_on_the_librarys_own_disk_cost_only_the_room_to_unpack_them(world):
    for _ in range(20):
        world.title()
    world.set_free(KEEP + 10)
    world.client.inter = str(world.library / ".inter")
    world.download("Amber", 10, got=10)
    under_way = world.library / ".inter" / f"Amber.1080p-GRP.#{world.downloads['Amber']}"
    write(under_way / "film.rar", 10)

    # 2 are free, and the film takes 10 before its archives go.
    assert world.evicts() == 8


def test_an_eviction_left_half_done_holds_room_back_a_while_and_says_so(world):
    for _ in range(20):
        world.title()
    world.half_evicted(2)
    world.set_free(KEEP)
    world.download("Amber", 5)

    # The space of the 2 that went may be on its way.
    assert world.evicts() == 3
    assert world.evicts() == 0
    assert world.notice(str(world.library))[0] == "making_room"

    world.now += timedelta(minutes=11)
    assert world.evicts() == 2


@pytest.mark.parametrize("lags", [True, False], ids=["space comes late", "space never comes"])
def test_the_rest_of_a_half_done_eviction_removed_late_costs_no_other_title_a_while(
    world, monkeypatch, lags
):
    for _ in range(20):
        world.title()
    world.half_evicted(2)
    world.set_free(KEEP)
    world.download("Amber", 1)
    world.now += timedelta(minutes=11)
    world.playing = frozenset()
    free = world.free()
    monkeypatch.setattr(run, "_free_now", lambda path: free)

    assert world.evicts() == 1  # what was left of it
    world.now += timedelta(minutes=9)
    assert world.evicts() == 0
    assert world.notice(str(world.library))[0] == "making_room"

    world.now += timedelta(minutes=2)
    if lags:
        monkeypatch.setattr(run, "_free_now", world.free)
    assert world.evicts() == (0 if lags else 1)


def test_a_restart_while_a_title_went_takes_no_other_until_its_space_is_back(world, monkeypatch):
    for _ in range(5):
        world.title(2)
    world.set_free(KEEP)
    world.download("Amber", 1)
    free = world.free()
    monkeypatch.setattr(run, "_free_now", lambda path: free)
    execute = run._Pass.execute

    def killed(self, only, disk):
        execute(self, only, disk)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run._Pass, "execute", killed)
        with pytest.raises(KeyboardInterrupt):
            world.run_pass()

    assert world.evicts() == 2  # the title that went, counted now
    assert sum(path.exists() for path in world.library.glob("Old */film.mkv")) == 4


def test_the_next_download_costs_a_title_once_the_last_ones_space_is_no_longer_waited_for(world):
    for _ in range(5):
        world.title()
    world.set_free(KEEP)
    world.download("Amber", 1)
    assert world.evicts() == 1
    world.download("Birch", 1)

    assert world.evicts() == 0
    assert world.notice(str(world.library))[0] == "making_room"
    world.now += timedelta(minutes=10)
    assert world.evicts() == 1


def test_a_clock_set_back_does_not_hold_room_back(world):
    for _ in range(20):
        world.title()
    world.half_evicted(2)
    world.set_free(KEEP)
    world.download("Amber", 5)
    world.now -= timedelta(days=1)

    assert world.evicts() == 5


@pytest.mark.parametrize("where", ["renamed", "copied on its own disk", "passing through"])
def test_a_completed_download_smaller_than_it_was_said_to_be_writes_no_more(world, where):
    for _ in range(10):
        world.title()
    world.client.dests["mm-beside"] = world.beside
    category = "mm-beside" if where == "copied on its own disk" else "mm-movies"
    library = world.second if where == "passing through" else world.library
    world.set_free(KEEP + 20, world.second)
    world.download("Amber", 10, library=library, category=category)
    write(world.client.dests[category] / "Amber.1080p-GRP" / "film.mkv", 6)
    world.to("Amber", "completed")
    # A copy needs its 6 beside those that go, and one to spare.
    world.set_free(7 if where == "copied on its own disk" else KEEP)

    assert world.evicts() == 0


def test_a_copy_under_way_is_taken_off_the_import_with_the_most_left(world):
    for _ in range(10):
        world.title()
    shared = world.library / "Season 1"
    for ref, units in (("Amber", 5), ("Birch", 10)):
        world.download(ref, units)
        world.imports(ref, [units], into=shared, came=world.beside)
    write(shared / PART, 5)
    world.set_free(5)

    # Each has 5 left, and all 15 beside them go once copied.
    assert world.evicts() == 0


def test_archives_that_go_just_after_the_free_space_is_read_cost_no_title(world, monkeypatch):
    for _ in range(10):
        world.title()
    world.client.inter = str(world.library / ".inter")
    world.download("Amber", 10, got=10)
    archive = world.library / ".inter" / f"Amber.1080p-GRP.#{world.downloads['Amber']}" / "a.rar"
    write(archive, 10)
    write(world.folder("Amber") / "film.mkv", 10)
    world.set_free(1)
    world.download("Birch", 5)
    playing = run._Pass.playing

    def free_then_gone(path):
        found = world.free(path)
        archive.unlink(missing_ok=True)
        return found

    def cancelling(self):
        world.to("Birch", "cancelled")
        monkeypatch.setattr(run, "_free_now", free_then_gone)
        return playing(self)

    monkeypatch.setattr(run._Pass, "playing", cancelling)

    assert world.evicts() == 0
    assert not archive.exists()


def test_what_is_written_to_go_again_just_before_the_free_space_is_read_costs_no_title(
    world, monkeypatch
):
    for _ in range(10):
        world.title()
    world.set_free(KEEP + 20, world.second)
    world.download("Amber", 8, library=world.second)
    film = world.folder("Amber") / "film.mkv"
    write(film, 7)
    world.set_free(3)
    for ref in ("Birch", "Cedar", "Damson", "Elder", "Fir"):
        world.download(ref, 2)
    playing = run._Pass.playing

    def written_then_free(path):
        if film.stat().st_size < 8 * UNIT:
            write(film, 1)
        return world.free(path)

    def cancelling(self):
        world.to("Fir", "cancelled")
        monkeypatch.setattr(run, "_free_now", written_then_free)
        return playing(self)

    monkeypatch.setattr(run._Pass, "playing", cancelling)

    # 2 are free and Amber's 8 go to the other disk: enough for the 8 to come and the 2 kept.
    assert world.evicts() == 0
    assert film.stat().st_size == 8 * UNIT


def test_a_title_that_goes_for_keep_free_is_not_said_to_go_for_a_download_passing_through(world):
    world.title()
    world.set_free(KEEP - 1)
    world.set_free(KEEP + 20, world.second)
    world.download("Amber", 1, library=world.second)

    assert world.evicts() == 1
    row = world.conn.execute("SELECT detail FROM audit_log WHERE action = 'evicted'").fetchone()
    assert row[0].startswith("keep_free:")


def test_a_disk_a_download_only_passes_through_loses_nothing_for_what_moves_on(world):
    for _ in range(10):
        world.title()
    world.set_free(KEEP + 1)
    world.set_free(KEEP + 20, world.second)
    world.download("Amber", 1, library=world.second)
    write(world.folder("Amber") / "film.mkv", 1)
    world.to("Amber", "completed")
    write(world.library / "other.bin", 2)

    # All but one of what is short goes to the other disk by itself.
    assert world.evicts() == 1


def test_a_disk_too_full_to_unpack_a_download_passing_through_is_made_room_on_for_it(world):
    for _ in range(10):
        world.title()
    world.set_free(6)
    world.set_free(KEEP + 20, world.second)
    world.download("Amber", 10, library=world.second)

    assert world.evicts() == 4
    row = world.conn.execute("SELECT detail FROM audit_log WHERE action = 'evicted'").fetchone()
    assert row[0] == "for:Amber"


@pytest.mark.parametrize("copied", [False, True], ids=["renamed", "copied"])
def test_only_a_copy_needs_room_beside_its_own_bytes(world, monkeypatch, copied):
    monkeypatch.setattr(unwritten, "ROOM_MARGIN", 4 * UNIT)
    for _ in range(10):
        world.title()
    world.download("Amber", 3, copied=copied)
    if copied:
        world.imports("Amber", [3])
    world.set_free(KEEP + 3)

    # The copy is refused with less than 7 free, for its 3 and the 4 it leaves.
    assert world.evicts() == (2 if copied else 0)


def test_a_better_copy_costs_no_more_than_it_takes_to_be_written_beside_the_old_file(world):
    for _ in range(10):
        world.title()
    world.download("Amber", 12)
    old = world.has_file("Amber", 10)
    world.set_free(8)

    # It takes 12 at once and one to spare, and gives 10 back: 8 + 5 - 12 + 10 are free in the end.
    assert world.evicts() == 5
    write(world.folder("Amber") / "film.mkv", 7)
    assert world.evicts() == 0
    write(world.folder("Amber") / "film.mkv", 5)
    assert world.evicts() == 0
    world.to("Amber", "completed")
    assert world.evicts() == 0
    old.unlink()
    world.to("Amber", "imported")
    assert world.free() == 11 * UNIT
    assert world.evicts() == 0


def test_a_better_copy_that_fails_gives_nothing_back(world):
    for _ in range(10):
        world.title()
    world.download("Amber", 5)
    world.has_file("Amber", 10)
    world.set_free(1)
    write(world.folder("Amber") / "film.mkv", 1)

    # 4 more are to come and one is spare, for which 0 are free.
    assert world.evicts() == 5
    world.to("Amber", "failed")
    # What it had written stays too.
    world.taken_out["Amber"] = "refused"
    write(world.library / "other.bin", 4)
    world.now += timedelta(minutes=10)
    assert world.evicts() == 1


@pytest.mark.parametrize(
    "why", ["linked", "gone", "outside the delete folders", "waits for a person"]
)
def test_an_old_file_that_may_not_go_or_give_its_space_back_is_not_counted_on(
    world, caplog, monkeypatch, why
):
    for _ in range(12):
        world.title()
    world.download("Amber", 12)
    old = world.has_file("Amber", 10)
    if why == "linked":
        os.link(old, world.library / "seed.mkv")
    elif why == "gone":
        old.unlink()
    elif why == "outside the delete folders":
        titles = ":".join(map(str, world.library.glob("Old *")))
        monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", titles)
    else:
        world.to("Amber", "held", UNREAD_RUNTIME)
        write(world.folder("Amber") / "film.mkv", 12)
    world.conn.commit()
    world.set_free(1 if why == "waits for a person" else 8)

    with caplog.at_level("INFO"):
        assert world.evicts() == (1 if why == "waits for a person" else 6)
    if why not in ("gone", "waits for a person"):
        assert "old.mkv is not counted" in caplog.text


@pytest.mark.parametrize("why", ["kept", "playing", "not in Plex"])
def test_an_old_file_the_import_deletes_whatever_is_said_of_it_is_counted_on(world, why):
    for _ in range(12):
        world.title()
    world.download("Amber", 12)
    world.has_file("Amber", 10)
    if why == "kept":
        keep_forever(world.conn, "old.mkv")
    elif why == "playing":
        world.playing = frozenset({"old.mkv"})
    else:
        world.conn.execute("DELETE FROM media_items WHERE id = 'old.mkv'")
        world.conn.commit()
    world.set_free(8)

    assert world.evicts() == 5


def test_a_pack_gives_back_only_the_files_whose_every_episode_it_brings(world):
    for _ in range(10):
        world.title()
    conn = world.conn
    show = store.add_series(conn, tmdb_id=900, title="Show", now=ISO)
    conn.execute(
        "UPDATE engine_series SET root_folder_id = ?, path = 'Show' WHERE id = ?",
        (world.root[world.library], show),
    )
    conn.commit()
    store.refresh_episodes(
        conn,
        show,
        [{"tmdb_episode_id": n, "season_number": 1, "episode_number": n} for n in range(1, 6)],
        ISO,
    )
    one, two, three, four, five = (e["id"] for e in store.list_episodes(conn, show))
    for name, episodes, units in (("a.mkv", (one, two), 2), ("b.mkv", (three, four), 3)):
        store.record_episode_file(conn, episodes, name, ISO, size_bytes=units * UNIT)
        world.listed(world.library / "Show" / name, units)
    grab = state.begin_grab(
        conn, tracking_id="Pack", kind="tv", title_id=show, release_title="Pack.1080p-GRP",
        origin="upgrade", now=ISO, episode_ids=(one, two, three, five), size_bytes=10 * UNIT,
    )  # fmt: skip
    world._listed("Pack", grab, 10, "mm-movies", 0)
    world.download("Birch", 10)
    world.set_free(14)

    # 20 are to come and 2 to be kept, for the 14 free and the 2 of the first file.
    assert world.evicts() == 6


def test_the_space_of_a_file_a_person_deletes_is_waited_for_like_any_other(world):
    for _ in range(10):
        world.title()
    seen = world.title(4)
    world.set_free(KEEP)
    free = world.free()
    delete_tracked_files(
        [{"path": str(seen), "size": 4 * UNIT}],
        allowed_roots=world.roots,
        note=partial(removed.note_removal, world.conn),
    )
    world.ghosts[world.library] += 4 * UNIT
    assert not seen.exists() and world.free() == free
    world.download("Amber", 5)

    assert world.evicts() == 1
    world.ghosts[world.library] = 0
    world.now += timedelta(hours=1)
    assert world.evicts() == 0


def test_a_queued_download_that_only_passes_through_waits_for_the_room_before_it(world):
    for _ in range(10):
        world.title()
    world.set_free(1000, world.second)
    world.client.inter = str(world.library / ".inter")
    for ref in ("Amber", "Birch"):
        world.download(ref, 10, library=world.second, category="mm-films", got=8)
    under_way = world.library / ".inter" / f"Amber.1080p-GRP.#{world.downloads['Amber']}"
    write(under_way / "film.rar", 8)
    queued = replace(world.jobs["Birch"], status=JobStatus.QUEUED, remaining_bytes=10 * UNIT)
    world.jobs["Birch"] = queued
    world.set_free(4)

    # Amber's last 2 fit, and all 10 of it go before Birch's 10 come.
    assert world.evicts() == 0
    world.set_free(1)
    assert world.evicts() == 1


def test_two_better_copies_are_each_given_the_room_the_other_leaves(world):
    for _ in range(12):
        world.title()
    for ref in ("Amber", "Birch"):
        world.download(ref, 12)
        world.has_file(ref, 10, f"{ref}.mkv")
        world.jobs[ref] = replace(world.jobs[ref], status=JobStatus.QUEUED)
    world.set_free(13)

    # Amber's 12 and one to spare fit, and 10 come back; then Birch's want 13 of the 11 there.
    assert world.evicts() == 2


@pytest.mark.parametrize("since", ["today", "last week"])
def test_a_better_copy_paused_for_days_no_longer_counts_the_old_file_as_going(world, since):
    for _ in range(12):
        world.title()
    world.download("Amber", 12, got=5)
    world.has_file("Amber", 10)
    write(world.folder("Amber") / "film.mkv", 5)
    world.jobs["Amber"] = replace(world.jobs["Amber"], status=JobStatus.PAUSED)
    if since == "last week":
        world.conn.execute(
            "UPDATE engine_grabs SET state_since = ?", ((NOW - timedelta(days=7)).isoformat(),)
        )
        world.conn.commit()
    world.set_free(8)

    # 7 are to come and 2 to be kept.
    assert world.evicts() == (0 if since == "today" else 1)


@pytest.mark.parametrize("where", ["downloading", "completed"])
def test_a_better_copy_still_makes_up_for_its_old_file_while_the_client_is_silent(world, where):
    for _ in range(12):
        world.title()
    world.download("Amber", 10)
    world.has_file("Amber", 10)
    write(world.folder("Amber") / "film.mkv", 10)
    world.to("Amber", where)
    world.set_free(0)
    world.client, world.jobs = None, {}

    assert world.evicts() == 0
    # Another program takes more than the old file gives back.
    write(world.library / "other.bin", 1)
    world.set_free(0)
    world.capacity[world.library] -= 9 * UNIT
    assert world.evicts() == 1


def test_room_is_made_for_a_download_the_client_had_none_to_unpack(world):
    for _ in range(12):
        world.title()
    world.client.inter = str(world.library / ".inter")
    grab = world.download("Amber", 6, got=6)
    world.conn.execute("UPDATE engine_grabs SET client_job_id = ?", (str(grab),))
    write(world.library / ".inter" / f"Amber.1080p-GRP.#{grab}" / "film.rar", 6)
    world.to("Amber", "held", "no_room: NZBGet says disk full")
    world.set_free(2)

    # Its archives go once it is unpacked beside them.
    assert world.evicts() == 4
    assert world.notice(str(world.library)) is None


def _way(world, root, category="mm-movies"):
    return unwritten.way_in(world.conn, world.engine.folders(), PathMapper([]), str(root), category)


def test_a_new_download_is_told_to_go_through_every_disk_as_often_as_it_lies_there(world):
    library, second, fast = str(world.library), str(world.second), world.fast
    world.client.dests |= {"mm-beside": world.beside, "mm-films": world.outside}
    (fast / ".inter").mkdir()
    world.client.inter = str(fast / ".inter")
    assert _way(world, library) == (Way(library),)
    assert _way(world, second) == (
        Way(second, margin=UNIT),
        Way(library, passing=True),
    )
    # Finished on the library's own disk but another mount: it lies there beside its copy.
    assert _way(world, library, "mm-beside") == (Way(library, times=2, margin=UNIT),)
    # Unpacked on a disk of no library, beside its archives.
    outside = Way(str(world.outside), times=2, passing=True, apart=True)
    assert _way(world, library, "mm-films") == (Way(library, margin=UNIT), outside)

    (world.library / ".inter").mkdir()
    world.client.inter = str(world.library / ".inter")
    assert _way(world, library) == (Way(library, times=2),)
    assert _way(world, second) == (
        Way(second, margin=UNIT),
        Way(library, times=2, passing=True),
    )
    world.client.inter = ""  # NZBGet then unpacks where it downloads to
    assert _way(world, library) == (Way(library, times=2),)

    world.client.inter, world.client.tells = "/not/here", False
    world.client.hidden = fast
    assert _way(world, library) == (
        Way(library),
        Way(library, times=2, unsure=True),
        Way(second, passing=True, unsure=True),
    )
    world.client = None
    assert _way(world, library) is None


def test_two_drives_of_one_size_with_as_much_free_are_not_taken_for_one(world, monkeypatch):
    monkeypatch.setattr(unwritten, "_usage", lambda folder: (10**12, 10**11))

    assert unwritten.library_disks(world.conn) == {
        str(world.library): str(world.library),
        str(world.second): str(world.second),
    }


def test_a_downloads_disk_that_hangs_costs_the_others_nothing_and_keeps_one_thread(
    world, monkeypatch
):
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.2)
    for n in range(4):
        world.download(f"Hung {n}", 2, category="mm-films", library=world.second)
    world.download("Amber", 2)
    freed = threading.Event()
    files_in = unwritten._files_in

    def hung(folder):
        if world.disk_of(folder) == world.fast:
            freed.wait(20)
        return files_in(folder)

    monkeypatch.setattr(unwritten, "_files_in", hung)
    before = threading.active_count()
    try:
        for _ in range(4):
            uses = world.engine.still_to_write()
            assert uses["Amber"] and [uses[f"Hung {n}"] for n in range(4)] == [None] * 4
        assert threading.active_count() <= before + 1
    finally:
        freed.set()


# --- From asked for to downloaded ----------------------------------------------------------------


class _Indexer:
    """Offers releases of a film, each of so many units."""

    def __init__(self, offers: dict[str, int]) -> None:
        self.offers = offers

    def search(self, kind, **_):
        return [
            NewznabItem(
                title=name, guid="g" if name == OFFERED else name, link="https://dl.example.invalid/get",
                size=units * UNIT, pubdate=NOW - timedelta(hours=3), indexer_id=1,
                categories=(), grabs=None, tvdbid=None, imdbid=None, tmdbid=None, tvmazeid=None,
            )
            for name, units in self.offers.items()
        ]  # fmt: skip


class _Grabber:
    """Sends what it is given to the client, as the grab that is then on its way."""

    def __init__(self, world: World) -> None:
        self.world = world

    def grab(self, verdict, ctx, **_):
        self.sent = verdict.candidate.name
        self.world.sent("wanted", ctx.unit.title_id, verdict.candidate.size_bytes)
        return "wanted"


OFFERED = "Glass.Harbour.2020.1080p.BluRay.x264-GRP"


@pytest.fixture
def search(world, monkeypatch):
    """Ask for a film of so many units, the only one the indexer has, or for one of several by name;
    how the search ends, with the name of what was sent."""
    monkeypatch.setattr(space, "MIN_FREE_AFTER_BYTES", 0)
    monkeypatch.setattr(specs, "MIN_FREE_AFTER_BYTES", 0)
    monkeypatch.setattr(allowance, "MIN_FREE_AFTER_BYTES", 0)
    monkeypatch.setattr(unwritten, "free_on", world.free)
    # Where a new download first lies: on no library's disk, unless a test says so.
    world.client.inter = str(world.fast / ".inter")
    (world.fast / ".inter").mkdir()
    world.set_free(1000, world.fast)
    conn = world.conn
    profile = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES ('Films', 'movie', 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')"
    ).lastrowid
    film = store.add_movie(
        conn, tmdb_id=77, title="Glass Harbour", year=2020, now=ISO, profile_id=profile
    )
    store.set_title_path(conn, "movie", film, world.root[world.library], "Glass Harbour (2020)")
    conn.execute("INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
                 " VALUES ('one', 'https://one.example.invalid', 'x', ?)", (ISO,))  # fmt: skip
    conn.commit()
    runners = []

    def ask(offers: int | dict[str, int], reason: str = "press") -> str | None:
        one = not isinstance(offers, dict)
        slot = IndexerSlot(id=1, name="one", client=_Indexer({OFFERED: offers} if one else offers))
        status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
        runner = SearchRunner([slot], status, _Grabber(world), clock=lambda: world.now)
        runner.start()
        runners.append(runner)
        ended = runner.run_job(search_state.enqueue(conn, Unit("movie", film), reason, ISO))
        return runner._grabber.sent if ended == "grabbed" and not one else ended

    yield ask
    for runner in runners:
        runner.stop()


def _asked_again(world) -> int:
    """How many searches are made again as there is room for what they found."""
    return wishes.search_again(world.conn, world.now)


def test_a_film_too_big_for_the_space_free_is_fetched_once_room_is_made_and_not_before(
    world, search, monkeypatch
):
    for _ in range(12):
        world.title()
    world.set_free(KEEP + 1)
    assert search(10) == "no_space"
    assert _asked_again(world) == 0
    free = world.free()
    late = [True]

    def free_on(path):
        return free if late[0] and world.disk_of(path) == world.library else world.free(path)

    monkeypatch.setattr(unwritten, "free_on", free_on)

    assert world.evicts() == 9
    assert _asked_again(world) == 0
    late[0] = False
    assert _asked_again(world) == 1
    assert _asked_again(world) == 1, "it waits in the queue, once"
    ((waiting,),) = world.conn.execute(
        "SELECT COUNT(*) FROM engine_search_jobs WHERE finished_at IS NULL"
    ).fetchall()
    assert waiting == 1
    assert search(10) == "grabbed"
    assert world.evicts() == 0
    assert world.engine.wishes() == ()


@pytest.mark.parametrize(
    "why",
    [
        "too few titles",
        "kept",
        "kept meanwhile",
        "playing",
        "no copy",
        "over the limit",
        "cannot be deleted",
        "gone already",
        "not recorded",
        "smaller than recorded",
        "in a library Plex does not list now",
    ],
)
def test_nothing_goes_for_a_film_whose_room_cannot_all_be_made_and_its_title_says_so(
    world, search, monkeypatch, why
):
    paths = [world.title(3) for _ in range(3 if why != "too few titles" else 2)]
    world.set_free(KEEP + 1)
    last = f"old{world.titles}"
    if why == "kept":
        keep_forever(world.conn, last)
    elif why == "playing":
        began = iter([frozenset()])  # it starts to play once the titles were lined up
        monkeypatch.setattr(
            run,
            "playing_now",
            lambda conn, read: PlayingNow(next(began, frozenset({last})), frozenset(), True),
        )
    elif why == "no copy":
        monkeypatch.setattr(
            run, "read_eviction_config", lambda conn: EvictionConfig("on", KEEP, 8, False, True)
        )
        monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
        monkeypatch.setattr(run, "check_now", lambda conn, title: CopyResult(title != last))
    elif why == "over the limit":
        # 7 are short, which three titles of 3 make.
        monkeypatch.setattr(
            run, "read_eviction_config", lambda conn: EvictionConfig("on", KEEP, 8, True, False)
        )
        monkeypatch.setattr(run, "left_today", lambda *a: 8 * UNIT)
    elif why == "kept meanwhile":

        def keep(conn, title):
            if title == last:
                keep_forever(conn, last)
            return CopyResult(True)

        monkeypatch.setattr(
            run, "read_eviction_config", lambda conn: EvictionConfig("on", KEEP, 8, False, True)
        )
        monkeypatch.setattr(run, "check_ahead", lambda *a, **k: {})
        monkeypatch.setattr(run, "check_now", keep)
    elif why == "cannot be deleted":
        paths[-1].parent.chmod(0o555)
    elif why == "gone already":
        paths.pop().unlink()
    elif why == "not recorded":
        world.conn.execute("UPDATE media_items SET tracked_files = NULL WHERE id = ?", (last,))
        world.conn.commit()
    elif why == "smaller than recorded":
        paths[-1].write_bytes(b"x" * (UNIT // 2))
    elif why == "in a library Plex does not list now":
        world.conn.execute("UPDATE media_items SET plex_library_id = 2 WHERE id = ?", (last,))
        world.conn.commit()
        disk = replace(world.library_disk(world.library), library_ids=("1", "2"))
        monkeypatch.setattr(
            run, "library_disks", lambda conn: [replace(disk, free_bytes=world.free())]
        )
        world.plex = {"1": "movie"}

    if why in ("gone already", "smaller than recorded"):
        world.set_free(KEEP + 1)
    try:
        assert search(8) == "no_space"
        assert world.evicts() == 0
        assert world.evicts() == 0
    finally:
        paths[-1].parent.chmod(0o755)

    assert all(path.exists() for path in paths)
    assert _asked_again(world) == 0
    kind, detail, need = world.notice(str(world.library))
    assert (kind, detail) == (
        "limit" if why == "over the limit" else "waiting",
        "for:Glass Harbour",
    )
    # No person waits for a search of it.
    runner = SimpleNamespace(waited_for=frozenset)
    parts = RuntimeParts(
        mode="on", connect=lambda: world.conn, runner=runner, grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    items, *_ = engine_queue(LiveEngine(parts, clock=lambda: NOW), NOW)
    [card] = [item for item in items if item["title"] == "Glass Harbour"]
    assert card["search_hint"].startswith("No room on the disk")


@pytest.mark.parametrize("units", [6, KEEP + 9])
def test_no_title_goes_for_a_release_that_may_be_another_films(world, search, units):
    for _ in range(12):
        world.title()
    store.add_movie(world.conn, tmdb_id=78, title="Glass Harbour", year=2021, now=ISO)
    world.conn.commit()
    world.set_free(KEEP + 5)

    # Also not one that would fit into the space that is kept free.
    assert search(units) == "unsure_no_space"
    assert world.evicts() == 0 and world.engine.wishes() == () and _asked_again(world) == 0

    world.set_free(KEEP + units)
    assert _asked_again(world) == 1
    assert search(units) == "grabbed"


def _live(world) -> LiveEngine:
    parts = RuntimeParts(
        mode="on", connect=lambda: world.conn, runner=SimpleNamespace(waited_for=frozenset), grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    return LiveEngine(parts, clock=lambda: NOW)


def _asks(world):
    """What a person is asked of the film searched for."""
    (kept,) = [q.kept for q in _live(world).queue()
               if q.title == "Glass Harbour" and q.key.tmdb_id == 77]  # fmt: skip
    return kept


LARGE = KEEP + 9


@pytest.fixture
def in_doubt(world, search):
    """A film found that may be another of its name, larger than all the room there is, and how
    to search again."""
    for _ in range(12):
        world.title()
    store.add_movie(world.conn, tmdb_id=78, title="Glass Harbour", year=2021, now=ISO)
    world.conn.commit()
    world.set_free(KEEP + 5)
    assert search(LARGE) == "unsure_no_space"
    return search


# As much in doubt, and better.
BETTER = "Glass.Harbour.2020.PROPER.1080p.BluRay.x264-OTHER"


def test_room_is_made_for_a_release_in_doubt_once_a_person_says_that_very_one_is_the_films(
    world, in_doubt
):
    asked = _asks(world)
    assert (asked.file, asked.found, asked.replaces) == (OFFERED, True, ())
    assert "Glass Harbour (2021)" in asked.why

    wishes.answer(world.conn, asked.ref, NOW, use=True)

    assert _asks(world) is None
    with pytest.raises(UnknownDownload):
        wishes.answer(world.conn, asked.ref, NOW, use=True)
    # Every search here is by a new process. Meanwhile none that is as much in doubt is taken.
    assert in_doubt({OFFERED: LARGE, BETTER: 4}) == "no_space"
    # The room it lacks, with what is kept free.
    assert world.evicts() == 4 + KEEP
    assert _asked_again(world) == 1
    assert in_doubt({OFFERED: LARGE, BETTER: 4}) == OFFERED


def test_a_copy_surely_the_films_that_fits_is_taken_while_the_chosen_one_waits(world, in_doubt):
    wishes.answer(world.conn, _asks(world).ref, NOW, use=True)
    world.conn.execute("DELETE FROM engine_movies WHERE tmdb_id = 78")
    world.conn.commit()
    assert in_doubt({OFFERED: LARGE, BETTER: 4}) == BETTER


def test_a_release_an_admin_refuses_is_asked_about_no_more_and_the_next_one_is(world, in_doubt):
    asked = _asks(world)

    wishes.answer(world.conn, asked.ref, NOW, use=False)

    assert _asks(world) is None and world.evicts() == 0
    with pytest.raises(UnknownDownload):
        wishes.answer(world.conn, asked.ref, NOW, use=False)
    # For the film it may really be of, it is as good as before.
    films = world.conn.execute("SELECT tmdb_id, id FROM engine_movies WHERE tmdb_id IN (77, 78)")
    blocked = {
        tmdb_id: state.is_blocklisted(world.conn, "movie", OFFERED, guid="g", title_id=film)
        for tmdb_id, film in films.fetchall()
    }
    assert blocked == {77: True, 78: False}
    assert in_doubt({OFFERED: LARGE}) == "none_taken"
    assert in_doubt({OFFERED: LARGE, BETTER: LARGE}) == "unsure_no_space"
    assert _asks(world).file == BETTER


def test_a_chosen_release_that_is_gone_is_told_of_once_and_no_other_counts_as_chosen(
    world, in_doubt
):
    wishes.answer(world.conn, _asks(world).ref, NOW, use=True)
    assert in_doubt({}) == "none_found"
    world.now += timedelta(hours=6)
    assert in_doubt({}) == "chosen_gone"
    assert in_doubt({}) == "none_found"
    assert in_doubt({BETTER: LARGE}) == "unsure_no_space"
    assert world.evicts() == 0


def test_a_choice_of_another_season_is_not_ended_by_a_search(world, in_doubt):
    wishes.answer(world.conn, _asks(world).ref, NOW, use=True)
    ((film,),) = world.conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 77").fetchall()
    (one,) = state.chosen_releases(world.conn, "movie", film)
    state._set_chosen(world.conn, "movie", film, [{**one, "season": 4}])
    world.conn.commit()
    assert in_doubt({}) == "none_found"
    assert len(state.chosen_releases(world.conn, "movie", film)) == 1


def test_a_choice_that_cannot_be_taken_any_more_ends_with_a_word(world, in_doubt):
    wishes.answer(world.conn, _asks(world).ref, NOW, use=True)
    state.add_blocklist(world.conn, "movie", 0, OFFERED, ISO, guid="g", indexer_id=1)
    assert in_doubt({OFFERED: LARGE}) == "chosen_over"
    assert state.titles_chosen_for(world.conn) == []


def test_with_eviction_off_a_person_is_asked_too_and_a_yes_alone_removes_nothing(world, in_doubt):
    world.conn.execute("UPDATE settings SET value = 'off' WHERE key = 'eviction_mode'")
    world.conn.commit()
    asked = _asks(world)
    assert asked.file == OFFERED

    wishes.answer(world.conn, asked.ref, NOW, use=True)

    assert _asks(world) is None and world.evicts() == 0


@pytest.mark.parametrize(
    "why", ["no longer wanted", "came meanwhile", "nowhere to download it to", "found days ago"]
)
def test_no_title_goes_for_a_film_that_room_would_not_bring(world, search, why):
    for _ in range(12):
        world.title()
    world.set_free(KEEP + 1)
    if why == "nowhere to download it to":
        world.set_free(5, world.fast)
    assert search(10) == "no_space"
    if why == "no longer wanted":
        world.conn.execute("UPDATE engine_movies SET monitored = 0 WHERE title = 'Glass Harbour'")
    elif why == "came meanwhile":
        ((film,),) = world.conn.execute(
            "SELECT id FROM engine_movies WHERE title = 'Glass Harbour'"
        ).fetchall()
        store.record_movie_file(world.conn, film, "film.mkv", ISO, size_bytes=UNIT)
    elif why == "found days ago":
        world.now += timedelta(days=1)
    world.conn.commit()

    assert world.evicts() == 0


@pytest.mark.parametrize(
    ("reason", "third_airs", "others", "failed"),
    [
        ("cutoff", ISO, False, 0),
        ("retry", (NOW + timedelta(days=9)).isoformat(), False, 0),
        ("backlog", (NOW + timedelta(days=9)).isoformat(), True, 0),
        ("backlog", ISO, False, 3),
    ],
    ids=[
        "a sweep for better copies",
        "a pack whose missing episode has not aired",
        "the right copies of files that are another show's",
        "a pack held back as better copies of the season failed lately",
    ],
)
def test_no_title_goes_for_what_only_takes_the_place_of_files_or_is_held_back(
    world, search, reason, third_airs, others, failed
):
    for _ in range(12):
        world.title()
    world.set_free(KEEP)
    conn = world.conn
    show = store.add_series(conn, tmdb_id=900, title="Show", now=ISO)
    conn.execute(
        "UPDATE engine_series SET root_folder_id = ?, path = 'Show'", (world.root[world.library],)
    )
    conn.commit()
    aired = [ISO, ISO, third_airs]
    store.refresh_episodes(
        conn,
        show,
        [{"tmdb_episode_id": n, "season_number": 1, "episode_number": n, "air_date_utc": at}
         for n, at in enumerate(aired, 1)],
        ISO,
    )  # fmt: skip
    episodes = [e["id"] for e in store.list_episodes(conn, show)]
    for n, episode in enumerate(episodes[:2]):
        store.record_episode_file(conn, (episode,), f"{n}.mkv", ISO, size_bytes=UNIT)
    if others:
        conn.execute("UPDATE engine_episode_files SET other_show_state = 'again'")
        conn.commit()
    for n in range(failed):
        grab = state.begin_grab(
            conn, tracking_id=f"bad {n}", kind="tv", title_id=show, release_title=f"Bad.{n}",
            origin="upgrade", now=ISO, episode_ids=episodes[:1], size_bytes=UNIT,
        )  # fmt: skip
        state.set_grab_state(conn, grab, "queued", ISO, client_job_id="1")
        state.set_grab_state(conn, grab, "failed", ISO, our_fault=False)
    job = search_state.enqueue(conn, Unit("tv", show, 1), reason, ISO)
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?, outcome = 'no_space'",
        (ISO, ISO),
    )
    conn.commit()
    pack = {"guid": "g", "release_title": "Show.S01", "size_bytes": 8 * UNIT, "rank": 0}
    pack["parsed"] = {"episode_ids": episodes}
    pack["rejection"] = json.dumps([{"kind": "other", "reason": "no_space", "text": "no room"}])
    state.record_candidates(conn, job, [pack], (NOW + timedelta(days=1)).isoformat())

    assert wishes.waiting(conn, NOW) == [] and world.evicts() == 0


@pytest.mark.parametrize("with_a_file", [False, True])
def test_a_pack_in_doubt_is_asked_about_only_where_it_takes_no_files_place(
    world, search, with_a_file
):
    conn = world.conn
    show = store.add_series(conn, tmdb_id=900, title="Show", now=ISO)
    conn.execute(
        "UPDATE engine_series SET root_folder_id = ?, path = 'Show'", (world.root[world.library],)
    )
    conn.commit()
    store.refresh_episodes(
        conn,
        show,
        [{"tmdb_episode_id": n, "season_number": 1, "episode_number": n, "air_date_utc": ISO}
         for n in (1, 2)],
        ISO,
    )  # fmt: skip
    episodes = [e["id"] for e in store.list_episodes(conn, show)]
    if with_a_file:
        store.record_episode_file(conn, (episodes[0],), "1.mkv", ISO, size_bytes=UNIT)
    job = search_state.enqueue(conn, Unit("tv", show, 1), "backlog", ISO)
    conn.execute(
        "UPDATE engine_search_jobs SET started_at = ?, finished_at = ?,"
        " outcome = 'unsure_no_space'",
        (ISO, ISO),
    )
    conn.commit()
    pack = {"guid": "g", "release_title": "Show.S01", "size_bytes": 8 * UNIT, "rank": 0}
    pack["parsed"] = {"episode_ids": episodes, "unsure": True}
    pack["rejection"] = json.dumps([{"kind": "other", "reason": "no_space", "text": "no room"}])
    state.record_candidates(conn, job, [pack], (NOW + timedelta(days=1)).isoformat())

    (kept,) = [q.kept for q in _live(world).queue() if q.title == "Show"]
    assert (kept is None) if with_a_file else (kept.file, kept.found) == ("Show.S01", True)


def _better(world, ref: str, units: int, *, got: int = 0) -> None:
    """A better copy of *units* nobody asked for, *got* of them downloaded to the fast disk."""
    number = world.download(ref, units, got=got)
    world.has_file(ref, 1, f"{ref}.mkv")
    world.conn.execute(
        "UPDATE engine_grabs SET origin = 'upgrade', asked = 0 WHERE tracking_id = ?", (ref,)
    )
    world.conn.commit()
    if got:
        write(world.fast / ".inter" / f"{ref}.1080p-GRP.#{number}" / "film.mkv", got)


def _states(world) -> dict[str, str]:
    return dict(world.conn.execute("SELECT tracking_id, state FROM engine_grabs").fetchall())


@pytest.mark.parametrize(
    ("how", "goes_on"),
    [
        ("sending", False),
        ("queued, not listed yet", False),
        ("queued", False),
        ("begun", False),
        ("begun here", False),
        ("of files that are another show's", False),
        ("being unpacked", True),
        ("asked for", True),
    ],
)
def test_no_title_goes_while_a_better_copy_nobody_asked_for_can_give_up_its_room(
    world, search, how, goes_on
):
    for _ in range(12):
        world.title()
    got = {"begun": 1, "being unpacked": 8, "asked for": 1}.get(how, 0)
    _better(world, "Better", 8, got=got)
    if how in ("sending", "queued, not listed yet"):
        world.to("Better", how.split(",")[0])
        world.jobs.pop("Better", None)
    elif how == "queued":
        world.jobs["Better"] = replace(world.jobs["Better"], status=JobStatus.QUEUED)
    elif how == "begun here":
        write(world.folder("Better") / "film.mkv", 3)
    elif how == "asked for":
        world.conn.execute("UPDATE engine_grabs SET asked = 1")
        world.conn.commit()
    elif "another show" in how:
        # Such a file counts as none for the search, so the right copy is no upgrade to it.
        world.conn.execute("UPDATE engine_grabs SET origin = 'backlog'")
        world.conn.commit()
    world.set_free(KEEP + 8)
    world.run_pass()
    assert "cancelled" not in _states(world).values(), "nothing else wants the room"

    found = search(6)
    evicted = world.evicts()

    assert (evicted > 0) is goes_on
    assert (_states(world)["Better"] != "cancelled") is goes_on
    if found == "no_space" and not goes_on:
        assert _asked_again(world) == 1
    # It is not sent again into the room it gave up.
    film = store.add_movie(world.conn, tmdb_id=555, title="Other", now=ISO)
    store.set_title_path(world.conn, "movie", film, world.root[world.library], "Other")
    assert allowance._rooms(world.conn).for_title(Unit("movie", film)) < 8 * UNIT


class _Episodes:
    """Offers releases of a show, by what follows its name and how many units each is, and says
    which were fetched; those *gone* it no longer has."""

    def __init__(self, offered: dict[str, int], gone: tuple[str, ...] = ()) -> None:
        self.offered, self.gone = offered, gone
        self.fetched: list[str] = []

    def search(self, kind, **_):
        [film] = _Indexer({OFFERED: 1}).search(kind)
        return [
            replace(
                film,
                title=f"Quiet.Engines.{of}.1080p.WEB-DL.H.264-GRP",
                guid=of,
                link=f"https://dl.example.invalid/{of}",
                size=units * UNIT,
            )
            for of, units in self.offered.items()
        ]

    def fetch_nzb(self, url):
        of = url.rpartition("/")[2]
        if of in self.gone:
            raise NewznabNotNzbError("no NZB")
        self.fetched.append(of)
        return b"<nzb/>"


class _Sent:
    """The download client as the grabber sends to it, which *refuses* some."""

    def __init__(self, world: World, refuses: tuple[str, ...] = ()) -> None:
        self.world, self.refuses = world, refuses

    def add_nzb(self, content, name, category, priority, tracking_id):
        if any(f".{of}." in name for of in self.refuses):
            raise DownloadRefusedError("no")
        ((size,),) = self.world.conn.execute(
            "SELECT size_bytes FROM engine_grabs WHERE tracking_id = ?", (tracking_id,)
        ).fetchall()
        self.world.jobs[tracking_id] = DownloadJob(
            client_id="1", tracking_id=tracking_id, name=name, status=JobStatus.DOWNLOADING,
            category=category, total_bytes=size, remaining_bytes=size, in_history=False,
        )  # fmt: skip
        return "1"


class _Hunt:
    """A show, or with no *files* the film, looked for by the real search and grabber, beside 12 titles that may go and *keep*
    units to keep free. Of each episode, *files* says whose file it has: none (""), or another show's,
    in the state given."""

    def __init__(
        self, world: World, files: list[str], indexer: _Episodes, client: _Sent, *, keep: int = 10
    ) -> None:
        self.world, self.indexer, conn = world, indexer, world.conn
        for _ in range(12):
            world.title()
        profile = conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES ('Shows', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
        ).lastrowid
        show = store.add_series(
            conn, tmdb_id=900, title="Quiet Engines", now=ISO, profile_id=profile
        )
        conn.execute(
            "UPDATE engine_series SET root_folder_id = ?, path = 'Quiet Engines'",
            (world.root[world.library],),
        )
        conn.commit()
        aired = (NOW - timedelta(days=400)).isoformat()
        listed = [
            {"tmdb_episode_id": n, "season_number": 1, "episode_number": n, "air_date_utc": aired}
            for n in range(1, len(files) + 1)
        ]
        store.refresh_episodes(conn, show, listed, ISO)
        for episode, whose in zip(store.list_episodes(conn, show), files, strict=True):
            if whose:
                name = f"wrong {episode['episode_number']}.mkv"
                file = store.record_episode_file(conn, (episode["id"],), name, ISO, size_bytes=UNIT)
                world.listed(world.library / "Quiet Engines" / name, 1)
                conn.execute(
                    "UPDATE engine_episode_files SET other_show_state = ? WHERE id = ?",
                    (whose, file),
                )
                conn.commit()
        if files:  # only the show is looked for
            conn.execute("UPDATE engine_movies SET monitored = 0")
        conn.execute("UPDATE settings SET value = ? WHERE key = 'keep_free_gb'", (str(keep),))
        conn.commit()
        ((film,),) = conn.execute("SELECT id FROM engine_movies WHERE tmdb_id = 77").fetchall()
        self.unit = Unit("tv", show, 1) if files else Unit("movie", film)
        status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: world.now)
        slots = [IndexerSlot(id=1, name="one", client=indexer)]
        grabber = Grabber(
            client, {1: slots[0]}, status, clock=lambda: world.now,
            categories={"tv": "mm-movies", "movie": "mm-movies"},
            pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _: None),
        )  # fmt: skip
        world.may_fetch = grabber.may_fetch
        self.new_runner = lambda: SearchRunner(slots, status, grabber, clock=lambda: world.now)
        self.runner = self.new_runner()

    def restart(self) -> None:
        """What the runner holds in memory is gone."""
        self.runner.stop()
        self.runner = self.new_runner()
        self.runner.start()

    def __enter__(self) -> _Hunt:
        self.runner.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.runner.stop()

    def search(self, reason: str = "backlog") -> str | None:
        now = self.world.now.isoformat()
        return self.runner.run_job(search_state.enqueue(self.world.conn, self.unit, reason, now))


class _Film(_Indexer):
    """Offers a 5-unit release of the film, and says how often it was fetched."""

    fetched = 0

    def fetch_nzb(self, url):
        self.fetched += 1
        return b"<nzb/>"


@pytest.mark.parametrize(
    ("why", "since"),
    [
        ("nothing", ""),
        ("given up on, and another copy asked for", ""),
        ("given up on, and another copy asked for", "since it was found"),
        ("deleted by hand", ""),
        ("deleted by hand", "since it was found"),
        ("blocklisted", "since it was found"),
        ("its indexer is at its daily limit", "since it was found"),
        ("its indexer is switched off", "since it was found"),
        ("its indexer is removed", "since it was found"),
    ],
)
def test_no_title_goes_for_a_release_that_would_not_be_taken_once_there_is_room(
    world, search, why, since
):
    for _ in range(12):
        world.title()
    conn = world.conn
    ((film,),) = conn.execute(
        "SELECT id FROM engine_movies WHERE title = 'Glass Harbour'"
    ).fetchall()
    status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: world.now)
    indexer = _Film({OFFERED: 5})
    slots = [IndexerSlot(id=1, name="one", client=indexer, daily_grab_limit=1)]
    indexers = {1: slots[0]}
    grabber = Grabber(
        _Sent(world), indexers, status, clock=lambda: world.now,
        categories={"movie": "mm-movies"}, pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _: None),
    )  # fmt: skip
    world.may_fetch = grabber.may_fetch
    runner = SearchRunner(slots, status, grabber, clock=lambda: world.now)

    def happens() -> None:
        if why == "blocklisted":
            state.add_blocklist(conn, "movie", film, OFFERED, ISO, guid="g", indexer_id=1)
        elif why == "its indexer is switched off":
            indexers[1] = replace(slots[0], enabled=False)
        elif why == "its indexer is removed":
            del indexers[1]
        elif why.startswith("its indexer"):
            status.record_grab(1)
        elif why != "nothing":
            error = DELETED_BY_HAND if "hand" in why else state.TRIED_ANOTHER
            name = OFFERED if "hand" in why else "Glass.Harbour.2020.720p.WEB-DL.x264-OLD"
            grab = state.begin_grab(
                conn, tracking_id="first", kind="movie", title_id=film, movie_id=film,
                release_title=name, origin="backlog", now=ISO, size_bytes=UNIT,
            )  # fmt: skip
            world.taken_out["first"] = "gone"
            state.cancel_grab(conn, grab, ISO, error=error)
        if why.startswith("given up"):
            conn.execute(
                "INSERT INTO engine_wanted_attempts (kind, title_id, failures, gave_up_at)"
                " VALUES ('movie', ?, ?, ?)",
                (film, state.FAILURE_CAP, ISO),
            )
            conn.commit()

    def go(reason: str) -> str | None:
        return runner.run_job(
            search_state.enqueue(conn, Unit("movie", film), reason, world.now.isoformat())
        )

    reason = "retry" if why.startswith("given up") else "backlog"
    world.set_free(KEEP + 1)
    runner.start()
    try:
        if not since:
            happens()
        found = go(reason)
        if since:
            happens()
        went = world.evicts()
        world.now += timedelta(minutes=1)
        if wishes.search_again(conn, world.now):
            go(reason)
    finally:
        runner.stop()
    taken = why == "nothing"
    assert (went, indexer.fetched) == ((4, 1) if taken else (0, 0))
    # Its row says that it waits for room only where room gets it fetched.
    assert found == ("no_space" if taken or since else "none_taken")


@pytest.mark.parametrize("spare", [0, 3, 8])
def test_the_right_copy_of_another_shows_file_waits_for_room_and_is_fetched_once(
    world, search, spare
):
    """Fetched into the room that is kept free, it would be stopped before a title goes, and
    fetched again."""
    conn = world.conn
    indexer = _Episodes({"S01E01": 5})
    hunt = _Hunt(world, ["again"], indexer, _Sent(world))
    world.set_free(10 + spare)
    parts = RuntimeParts(
        mode="on", connect=lambda: conn, runner=SimpleNamespace(waited_for=frozenset),
        grabber=None, watcher=None,
        workers=None, client_for=lambda: None, mapper=PathMapper([]), slots={},
    )  # fmt: skip
    engine = LiveEngine(parts, clock=lambda: world.now)
    searched = 0

    def go_on(hours: int) -> None:
        nonlocal searched
        for _ in range(hours * 12):
            world.now += timedelta(minutes=5)
            for due in planner.due_searches(conn, world.now):
                searched += 1
                hunt.search(due.reason)
            assert world.evicts() == 0

    with hunt:
        go_on(4)
        assert len(indexer.fetched) == (spare > 5)
        assert searched <= 6
        if spare < 5:
            [row] = [q for q in engine.queue() if q.title == "Quiet Engines"]
            assert row.attention == DISK_FULL
            world.set_free(18)
            go_on(9)
    assert len(indexer.fetched) == 1 and list(_states(world).values()) == ["queued"]


@pytest.mark.parametrize("dead", ["gone", "refused"])
def test_no_title_goes_for_a_dead_release_beside_a_right_copy_held_for_room(world, search, dead):
    second = ("S01E02",)
    indexer = _Episodes({"S01E01": 5, "S01E02": 5}, gone=second if dead == "gone" else ())
    client = _Sent(world, refuses=second if dead == "refused" else ())
    with _Hunt(world, ["again", ""], indexer, client) as hunt:
        world.set_free(10)
        assert hunt.search() == "no_space"

        assert world.evicts() == 0 and _asked_again(world) == 0


@pytest.mark.parametrize("told_by", ["the next round", "the next search"])
def test_a_choice_ends_and_no_title_goes_for_it_once_part_of_it_came_another_way(
    world, search, told_by
):
    """Of a release that is likely one file of both episodes."""
    conn = world.conn
    with _Hunt(world, ["", ""], _Episodes({"S01E01E02": 23}), _Sent(world)) as hunt:
        store.add_series(conn, tmdb_id=901, title="Quiet Engines", year=2024, now=ISO)
        namesakes.link(conn)
        conn.commit()
        # The titles there are make its room.
        world.set_free(22)
        assert hunt.search("press") == "unsure_no_space"
        (asked,) = wishes.in_question(conn, world.now)
        wishes.answer(conn, asked.ref, world.now, use=True)
        assert world.engine.wishes() != ()

        episode = store.list_episodes(conn, hunt.unit.title_id)[0]["id"]
        store.record_episode_file(conn, (episode,), "1.mkv", ISO, size_bytes=UNIT)
        assert world.evicts() == 0
        if told_by == "the next round":
            _asked_again(world)
            last = "SELECT outcome FROM engine_search_jobs WHERE outcome IS NOT NULL"
            assert [row[0] for row in conn.execute(last)] == ["chosen_over"]
            # What of it is still missing is looked for.
            assert search_state.waiting_units(conn) == {hunt.unit}
        else:
            assert hunt.search() == "chosen_over"
        assert state.titles_chosen_for(conn) == []


def test_a_missing_episode_gets_its_room_beside_a_right_copy_held_for_room(world, search):
    indexer = _Episodes({"S01E01": 5, "S01E02": 12})
    with _Hunt(world, ["again", ""], indexer, _Sent(world)) as hunt:
        world.set_free(10)
        assert hunt.search() == "no_space"

        assert world.evicts() > 0 and _asked_again(world) == 1
        assert hunt.search() == "grabbed"
    assert indexer.fetched == ["S01E02"]


@pytest.mark.parametrize("single", [True, False])
def test_a_pack_that_also_brings_right_copies_is_taken_only_where_no_single_does(
    world, search, single
):
    indexer = _Episodes({"S01": 12} | ({"S01E02": 4} if single else {}))
    with _Hunt(world, ["again", ""], indexer, _Sent(world)) as hunt:
        world.set_free(14)
        assert hunt.search() == "grabbed"

    assert indexer.fetched == ["S01E02" if single else "S01"]
    assert (world.evicts() == 0) is single


def test_a_pack_that_brings_nothing_but_right_copies_waits_and_no_title_goes_for_it(world, search):
    indexer = _Episodes({"S01": 12})
    with _Hunt(world, ["again", "again", "asked"], indexer, _Sent(world)) as hunt:
        world.set_free(14)
        assert hunt.search() == "no_space"
        assert world.evicts() == 0
        world.set_free(60)
        assert hunt.search() == "grabbed"
    assert world.evicts() == 0


@pytest.mark.parametrize("marked", ["asked", "again"])
def test_no_title_goes_for_the_copy_of_a_marked_file_whoever_starts_its_search(
    world, search, marked
):
    indexer = _Episodes({"S01E01": 12})
    with _Hunt(world, [marked], indexer, _Sent(world)) as hunt:
        # It fits on the disk, but only in what is to stay free.
        world.set_free(14)
        assert hunt.search("press") == "no_space"
        assert world.evicts() == 0 and indexer.fetched == []

        world.set_free(22)
        assert hunt.search("press") == "grabbed"
        # Nor for the rest of it, once something else has filled the disk.
        world.set_free(14)
        assert world.evicts() == 0


@pytest.mark.parametrize("marked", ["asked", "again"])
def test_room_is_made_for_the_very_release_a_person_picks_in_place_of_a_marked_file(
    world, search, marked
):
    with _Hunt(world, [marked], _Episodes({"S01E01": 12}), _Sent(world)) as hunt:
        world.set_free(14)
        [release] = hunt.runner.search_releases(TitleKey("tv", 900), 1)
        verdict, ctx = hunt.runner.verdict_for(release, replace_existing=True)
        hunt.runner._grabber.grab(verdict, ctx, origin="press", replace_existing=True, picked=True)
        assert world.evicts() > 0


@pytest.mark.parametrize("reason", ["press", "backlog"])
@pytest.mark.parametrize(
    ("files", "makes_room"),
    [(["asked", "again", ""], False), (["asked", ""], True), (["again", "", ""], True)],
    ids=["one of three missing", "one of two", "two of three"],
)
@pytest.mark.parametrize("size", [12, 15], ids=["fits in what stays free", "does not fit"])
def test_a_pack_with_a_marked_file_makes_room_only_while_half_of_it_is_missing(
    world, search, files, makes_room, size, reason
):
    with _Hunt(world, files, _Episodes({"S01": size}), _Sent(world)) as hunt:
        world.set_free(14)
        fits = size == 12
        assert hunt.search(reason) == ("grabbed" if fits and makes_room else "no_space")
        assert (world.evicts() > 0) is makes_room

        # With room to spare it is taken either way.
        world.set_free(40)
        if not (fits and makes_room):
            assert hunt.search(reason) == "grabbed"


class _Hidden(_Episodes):
    """Has one release of 12 units, which an ordinary search by the title's ids does not bring:
    it carries none, and the *name* it is asked by, or it is on the third page."""

    def __init__(self, name: str, of: str, *, page: bool) -> None:
        super().__init__({of: 12})
        self.name, self.page = name, page
        self.asked: list[tuple[str, int]] = []
        self.posted = False

    def search(self, kind, *, ids=None, query=None, offset=0, **_):
        self.asked.append(("id" if ids else str(query), offset))
        [film] = _Indexer({OFFERED: 12}).search(kind)
        if self.page and ids and offset < 200:
            return [
                replace(film, title=f"Other.Film.{offset + n}.1999.1080p", guid=f"{offset + n}")
                for n in range(100)
            ]
        named = str(query).startswith(self.name)
        if not self.posted or (not ids or offset != 200 if self.page else ids or not named):
            return []
        [of] = self.offered
        title = f"{self.name.replace(' ', '.')}.{of}.1080p.WEB-DL.H.264-GRP"
        return [replace(film, title=title, guid=of, link=f"https://dl.example.invalid/{of}")]


@pytest.mark.parametrize(
    ("what", "name", "page"),
    [
        ("an episode", "Quiet Engines", False),
        ("an episode", "Silent Motors", False),
        ("an episode", "Quiet Engines", True),
        ("the film", "Silent Bay", False),
        ("the film", "Glass Harbour", True),
    ],
)
def test_what_room_was_made_for_is_asked_for_as_it_was_found(world, search, what, name, page):
    film = what == "the film"
    indexer = _Hidden(name, "2020" if film else "S01E01", page=page)
    conn = world.conn
    with _Hunt(world, [] if film else [""], indexer, _Sent(world)) as hunt:
        conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        conn.commit()
        table = "movie" if film else "series"
        store.add_alias(conn, table, hunt.unit.title_id, name, "xem")
        world.set_free(10)
        for _ in range(8):
            world.now += timedelta(hours=1)
            if hunt.search() == "no_space":
                break
            indexer.posted = True
        # While there is still no room, it is looked for as ever.
        ordinary = len(indexer.asked)
        assert _asked_again(world) == 0

        assert world.evicts() == 12 and _asked_again(world) == 1
        hunt.restart()
        assert hunt.search() == "grabbed"
    assert len(indexer.asked) - ordinary <= 6


def test_without_room_a_title_is_asked_for_no_more_than_ever(world, search):
    indexer = _Hidden("Quiet Engines", "S01E01", page=False)
    indexer.posted = True
    with _Hunt(world, [""], indexer, _Sent(world)) as hunt:
        world.conn.execute("UPDATE engine_series SET tvdb_id = 4242")
        world.conn.commit()
        world.set_free(10)
        while hunt.search() != "no_space":
            world.now += timedelta(hours=1)
        indexer.asked.clear()
        world.now += timedelta(hours=1)

        assert hunt.search() == "none_found" and [how for how, _ in indexer.asked] == ["id"]


@pytest.mark.parametrize("last", ["", "asked"])
@pytest.mark.parametrize("single", [True, False])
def test_room_is_made_for_a_pack_that_also_brings_right_copies_only_where_no_single_does(
    world, search, single, last
):
    indexer = _Episodes({"S01": 9} | ({"S01E02": 4} if single else {}))
    with _Hunt(world, ["again", last], indexer, _Sent(world), keep=1) as hunt:
        # Neither fits.
        world.set_free(3)
        assert hunt.search() == "no_space"

        # An episode that is missing is what room is made for: a file is there of the asked one.
        assert world.evicts() == (0 if last else 2 if single else 7)


def _stopped(world, *, archives: Path | None = None, library: Path | None = None) -> Path:
    """A better copy of 8, of which 5 are there, in *archives* or as a film; its file."""
    for _ in range(14):
        world.title()
    if archives:
        archives.mkdir(exist_ok=True)
        world.client.inter = str(archives)
    number = world.download("Better", 8, got=5, library=library)
    world.has_file("Better", 1)
    world.conn.execute("UPDATE engine_grabs SET origin = 'upgrade', asked = 0")
    world.conn.commit()
    name = "Better.1080p-GRP"
    file = (
        archives / f"{name}.#{number}" / "film.rar" if archives else world.inside / name / "a.mkv"
    )
    write(file, 5)
    return file


@pytest.mark.parametrize(
    ("kind", "wanted"), [("archives", 6), ("a film", 9), ("archives of one for another disk", 6)]
)
def test_all_a_stopped_better_copy_has_on_a_disk_is_waited_for_until_the_client_removed_it(
    world, search, kind, wanted
):
    world.set_free(1000, world.second)
    elsewhere = world.second if "another" in kind else None
    archives = world.library / ".inter" if "archives" in kind else None
    file = _stopped(world, archives=archives, library=elsewhere)
    world.set_free(KEEP + 5)
    assert search(wanted) == "no_space"
    world.run_pass()
    assert _states(world)["Better"] == "cancelled"

    went = 0
    for minute in (1, 9, 12, 30, 23 * 60):
        # The download client is down, and its files stay.
        world.now = NOW + timedelta(minutes=minute)
        went += world.evicts()
        assert world.notice(str(world.library))[0] == "making_room"
    assert went == 0

    file.unlink()
    went += world.evicts()
    world.taken_out["Better"] = "gone"
    went += world.evicts()
    assert went == 0 and world.free() >= (KEEP + wanted) * UNIT


def test_a_restart_just_after_a_better_copy_is_stopped_still_waits_for_what_it_has(
    world, search, monkeypatch
):
    _stopped(world, archives=world.library / ".inter")
    world.set_free(KEEP + 5)
    assert search(6) == "no_space"
    take_back = world.engine.take_back

    def killed(ref):
        take_back(ref)
        raise SystemExit

    monkeypatch.setattr(world.engine, "take_back", killed)
    with pytest.raises(SystemExit):
        world.run_pass()
    assert _states(world)["Better"] == "cancelled"
    assert world.evicts() == 0


def test_what_a_stopped_download_has_is_not_waited_for_once_the_client_will_not_remove_it(
    world, search
):
    _stopped(world, archives=world.library / ".inter")
    world.set_free(KEEP + 5)
    assert search(6) == "no_space"
    assert world.evicts() == 0
    world.taken_out["Better"] = "refused"
    assert world.evicts() == 5, "it is unpacked beside its archives"


@pytest.mark.parametrize("replaces", [False, True])
def test_what_a_download_passing_through_has_is_waited_for_while_the_client_is_down(
    world, replaces
):
    world.title(3)
    inter = world.library / ".inter"
    world.client.inter = str(inter)
    number = world.download("Film", 8, got=5, library=world.second)
    if replaces:
        world.has_file("Film", 1)
    write(inter / f"Film.1080p-GRP.#{number}" / "film.rar", 5)
    world.set_free(1000, world.second)
    world.set_free(3)
    assert world.evicts() == 0
    world.set_free(0)
    world.client = None
    assert world.evicts() == 0
    world.to("Film", "cancelled")
    assert world.evicts() == 0
    assert world.notice(str(world.library))[0] == "making_room"


def test_what_a_download_a_person_cancelled_has_is_waited_for_too(world):
    world.title(3)
    inter = world.library / ".inter"
    world.client.inter = str(inter)
    number = world.download("Film", 8, got=5, library=world.second)
    write(inter / f"Film.1080p-GRP.#{number}" / "film.rar", 5)
    world.set_free(1000, world.second)
    world.set_free(3)
    assert world.evicts() == 0
    world.set_free(0)
    world.to("Film", "cancelled")
    assert world.evicts() == 0
    world.taken_out["Film"] = "gone"
    world.now += timedelta(minutes=1)
    assert world.evicts() == 0
    world.now += timedelta(minutes=11)
    assert world.evicts() == 3


@pytest.mark.parametrize("client", ["removes it at once", "removes it later", "is down"])
@pytest.mark.parametrize("by", ["a person", "its title being evicted", "failing"])
def test_a_restart_just_after_a_download_is_stopped_still_waits_for_what_it_has(
    world, search, client, by
):
    for _ in range(14):
        world.title()
    inter = world.library / ".inter"
    inter.mkdir()
    world.client.inter = str(inter)
    number = world.download("Mine", 8, got=5)
    archives = inter / f"Mine.1080p-GRP.#{number}" / "film.rar"
    write(archives, 5)
    world.set_free(KEEP + 8)
    assert world.evicts() == 0

    def removed_by_the_client():
        archives.unlink()
        # Its space comes late.
        world.ghosts[world.library] += 5 * UNIT
        world.taken_out["Mine"] = "gone"

    if by == "a person":
        state.cancel_grab(world.conn, world.downloads["Mine"], ISO, error="stopped")
    elif by == "failing":
        state.fail_release(world.conn, world.downloads["Mine"], ISO, error="unpack FAILURE")
    else:
        state.set_grab_state(world.conn, world.downloads["Mine"], "cancelled", ISO)
    world.jobs.pop("Mine")
    assert search(6) == "no_space"
    if client == "removes it at once":
        removed_by_the_client()
    forget_the_process()
    for minute in (1, 2, 3):
        world.now = NOW + timedelta(minutes=minute)
        if minute == 2 and client == "removes it later":
            removed_by_the_client()
        assert world.evicts() == 0


def _being_fetched(world, ref: str, units: int, got: int) -> Path:
    """A download of *units* whose archives, *got* of them so far, lie on the library's disk."""
    inter = world.library / ".inter"
    inter.mkdir(exist_ok=True)
    world.client.inter = str(inter)
    number = world.download(ref, units, got=got)
    archives = inter / f"{ref}.1080p-GRP.#{number}" / "film.rar"
    write(archives, got)
    return archives


@pytest.mark.parametrize("seen", ["before", "never"])
def test_what_a_download_wrote_since_the_last_pass_is_waited_for_once_it_is_stopped(
    world, search, seen
):
    for _ in range(14):
        world.title()
    world.set_free(KEEP + 12)
    if seen == "never":
        assert world.evicts() == 0
    archives = _being_fetched(world, "Mine", 8, got=1)
    if seen == "before":
        assert world.evicts() == 0
    write(archives, 4)
    world.jobs["Mine"] = replace(world.jobs["Mine"], remaining_bytes=3 * UNIT)
    state.cancel_grab(world.conn, world.downloads["Mine"], ISO, error="stopped")
    world.jobs.pop("Mine")

    # Beside its archives 7 need 14 at once, for which what is free and the 5 are enough.
    world.set_free(9)
    assert search(7) == "no_space"
    assert world.evicts() == 0


def test_the_source_of_a_copy_just_imported_is_waited_for_until_it_is_removed(world):
    for _ in range(3):
        world.title()
    world.set_free(1000, world.second)
    world.download("Film", 5, library=world.second)
    (target,) = world.imports("Film", [5], into=world.second / "Film", came=world.inside)
    write(target, 5)
    world.set_free(0)
    assert world.evicts() == 0
    world.conn.execute("UPDATE engine_import_steps SET step = 'done'")
    world.conn.commit()

    world.taken_out["Film"] = "not yet"
    state.set_grab_state(world.conn, world.downloads["Film"], "imported", ISO)
    assert [one.held_for for one in removed.removals(world.conn)] == ["Film"]
    assert world.evicts() == 0
    world.taken_out["Film"] = "refused"
    assert world.evicts() == KEEP


def test_what_an_import_put_in_the_library_is_not_waited_for(world):
    for _ in range(3):
        world.title()
    world.download("Film", 5, copied=True)
    (target,) = world.imports("Film", [5])
    write(target.parent / PART, 4)
    world.set_free(KEEP + 1)
    assert world.evicts() == 0
    (target.parent / PART).rename(target)
    write(target, 1)

    world.taken_out["Film"] = "not yet"
    state.set_grab_state(world.conn, world.downloads["Film"], "imported", ISO)
    world.set_free(0)
    assert world.evicts() == KEEP


@pytest.mark.parametrize("client", ["answers", "is down"])
def test_a_finished_download_that_turns_out_bad_is_waited_for(world, client):
    for _ in range(3):
        world.title()
    world.download("Film", 5, got=5)
    write(world.folder("Film") / "film.mkv", 5)
    world.set_free(KEEP)
    assert world.evicts() == 0
    world.to("Film", "importing")
    if client == "is down":
        world.run_pass()
        world.client = None

    state.fail_release(world.conn, world.downloads["Film"], ISO, error="no video")
    world.set_free(0)
    assert world.evicts() == 0
    world.taken_out["Film"] = "refused"
    assert world.evicts() == KEEP


def _waits(world) -> set[str]:
    """What the notices say making room waits for."""
    rows = world.conn.execute("SELECT detail FROM eviction_notices")
    return {WAITS_FOR[detail] for (detail,) in rows if detail in WAITS_FOR}


def test_that_nothing_goes_until_the_client_first_answers_is_told_until_it_does(world, monkeypatch):
    world.title(3)
    world.set_free(0)
    client, world.client = world.client, None
    monkeypatch.setattr(world.engine, "client_known", lambda: world.client is not None)
    for _ in range(2):
        assert world.evicts() == 0
        assert _waits(world) == {"Making room waits for NZBGet to answer."}

    world.client = client
    assert world.evicts() == 3
    assert not _waits(world)


@pytest.mark.parametrize("asked", ["each minute", "in between"])
def test_that_a_disk_counts_on_what_a_silent_client_has_there_is_told_until_it_answers(
    world, monkeypatch, asked
):
    world.title(3)
    archives = _being_fetched(world, "Film", 6, got=6)
    write(world.folder("Film") / "_unpack" / "film.mkv", 6)
    world.set_free(0)
    assert world.evicts() == 0 and not _waits(world)
    client, world.client = world.client, None
    if asked == "in between":
        # A pass that has nothing to do is cut short.
        monkeypatch.setattr(run, "_last_in_full", world.now)
        run.run_eviction(world.conn, "secret", now=world.now)
    else:
        assert world.evicts() == 0
    assert _waits(world) == {"Making room waits for NZBGet to answer."}

    world.client = client
    archives.unlink()
    assert world.evicts() == 0
    assert not _waits(world)


def test_that_a_disk_waits_for_a_stopped_downloads_files_is_told_until_they_are_gone(world):
    world.title(3)
    archives = _being_fetched(world, "Film", 8, got=5)
    world.set_free(9)
    assert world.evicts() == 0
    world.set_free(0)
    state.cancel_grab(world.conn, world.downloads["Film"], ISO, error="stopped")
    world.jobs.pop("Film")
    assert world.evicts() == 0
    assert _waits(world) == {
        "Making room waits for NZBGet to remove the files of a download that is over."
    }

    archives.unlink()
    world.taken_out["Film"] = "gone"
    assert world.evicts() == 0
    assert not _waits(world)


@pytest.mark.parametrize(
    "kept",
    [
        "as it was",
        "nothing",
        "something unreadable",
        "an infinite number",
        "of before eviction was off",
    ],
)
def test_a_restart_while_the_client_is_down_takes_no_title_for_what_archives_give_back(
    world, monkeypatch, kept
):
    for _ in range(6):
        world.title()
    inter = world.library / ".inter"
    world.client.inter = str(inter)
    number = world.download("Film", 5, got=5)
    write(inter / f"Film.1080p-GRP.#{number}" / "film.rar", 5)
    write(world.folder("Film") / "_unpack" / "film.mkv", 5)
    world.set_free(0)
    assert world.evicts() == 0
    if "off" in kept:
        world.conn.execute("UPDATE eviction_meta SET value = '{}' WHERE key = 'there'")
        for mode in ("off", "on"):
            world.conn.execute("UPDATE settings SET value = ? WHERE key = 'eviction_mode'", (mode,))
            world.conn.commit()
            if mode == "off":
                world.run_pass()
    elif kept == "nothing":
        world.conn.execute("DELETE FROM eviction_meta WHERE key = 'there'")
    elif kept == "something unreadable":
        world.conn.execute("UPDATE eviction_meta SET value = '{\"Film\": 3' WHERE key = 'there'")
    elif kept == "an infinite number":
        endless = json.dumps({"Film": {str(world.library): [float("inf"), 0]}})
        world.conn.execute("UPDATE eviction_meta SET value = ? WHERE key = 'there'", (endless,))
    world.conn.commit()

    forget_the_process()
    client, world.client = world.client, None
    monkeypatch.setattr(world.engine, "client_known", lambda: world.client is not None)
    assert world.evicts() == 0
    assert world.evicts() == 0
    world.client = client
    assert world.evicts() == 0
    world.set_free(-7)
    assert world.evicts() == 4, "what the archives do not give back"


def test_a_file_another_title_shares_is_not_counted_on_to_go(world, search):
    first, second = world.title(3), world.title(3)
    shared = second.with_name("both.mkv")
    write(shared, 3)
    tracks(world.conn, "old2", second, shared)
    world.listed(shared, 0)
    tracks(world.conn, shared.name, shared)
    world.set_free(KEEP)

    assert search(9) == "no_space"
    assert world.evicts() == 0
    assert first.exists() and second.exists()
    assert world.notice(str(world.library))[0] == "waiting"

    assert search(6) == "no_space"
    assert world.evicts() == 6
    assert shared.exists()


def test_no_title_goes_beside_one_a_person_is_deleting(world, search):
    first, second = world.title(3), world.title(3)
    world.set_free(KEEP)
    assert search(6) == "no_space"
    world.conn.execute(
        "INSERT INTO delete_intents (media_item_id, target_kind, target_id, started_at)"
        " VALUES ('old2', 'engine', 'x', ?)",
        (ISO,),
    )
    world.conn.commit()

    assert world.evicts() == 0
    assert first.exists() and second.exists()


def test_no_disk_is_read_while_the_database_is_held_for_writing(world, search, monkeypatch):
    world.title(3), world.title(3)
    world.set_free(KEEP + 1)
    assert search(7) == "no_space"
    read: list[tuple[str, bool]] = []

    def watched(name, real):
        def reads(*asked):
            read.append((name, world.conn.in_transaction))
            return real(*asked)

        return reads

    names = {"_unavailable_for": deletions, "_new_copy": deletions, "why_not_deletable": removal}
    for name, module in names.items():
        monkeypatch.setattr(module, name, watched(name, getattr(module, name)))

    assert world.evicts() == 6

    assert {name for name, _ in read} == set(names)
    assert not [name for name, writing in read if writing]


def test_no_more_better_copies_give_up_their_room_than_it_takes(world, search):
    for _ in range(12):
        world.title()
    for ref, units in (("Small", 2), ("Fits", 5), ("Large", 9)):
        _better(world, ref, units, got=1)
    world.set_free(KEEP + 16)

    # 16 are to come and 5 more are wanted.
    assert search(5) == "no_space"
    assert world.evicts() == 0
    assert _asked_again(world) == 1
    gone = [ref for ref, state in _states(world).items() if state == "cancelled"]
    assert gone == ["Fits"]


def test_a_restart_halfway_through_making_room_for_a_film_takes_no_title_twice(
    world, search, monkeypatch
):
    for _ in range(8):
        world.title(2)
    world.set_free(KEEP)
    assert search(6) == "no_space"
    execute = run._Pass.execute
    began = []

    def killed(self, only, disk):
        began.append(only)
        execute(self, only, disk)
        if len(began) == 2:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(run._Pass, "execute", killed)
        with pytest.raises(KeyboardInterrupt):
            world.run_pass()

    for _ in range(3):
        world.run_pass()
        world.now += timedelta(minutes=6)
    assert sum(path.exists() for path in world.library.glob("Old */film.mkv")) == 5
    assert _asked_again(world) == 1


@pytest.mark.parametrize("went", [0, 1, 2])
def test_a_restart_as_a_title_goes_waits_only_for_the_space_of_what_went(
    world, search, monkeypatch, went
):
    world.title(2), world.title(2)
    films = [world.library / "Old 1" / name for name in ("film.mkv", "second.mkv")]
    write(films[1], 2)
    tracks(world.conn, "old1", *films)
    world.set_free(KEEP)
    assert search(6) == "no_space"

    def killed(self, candidate, detail, disk):
        for path in films[:went]:
            removed.note_removal(world.conn, str(path), 2 * UNIT)
            path.unlink()
        world.ghosts[world.library] += went * 2 * UNIT
        raise SystemExit

    with monkeypatch.context() as while_killed:
        while_killed.setattr(run._Pass, "evict", killed)
        with pytest.raises(SystemExit):
            world.run_pass()
    world.now += timedelta(minutes=11)

    if went:
        assert world.evicts() == 2 * went  # what went, counted now
        assert (world.library / "Old 2" / "film.mkv").exists()
        assert world.notice(str(world.library))[0] == "stopped"
    else:
        assert world.evicts() == 6


def test_a_film_for_a_second_library_on_one_disk_is_not_given_the_first_ones_room(world, search):
    beside = store.add_root_folder(world.conn, "movie", str(world.beside), ISO)
    world.conn.execute(
        "UPDATE engine_movies SET root_folder_id = ? WHERE title = 'Glass Harbour'", (beside,)
    )
    world.conn.commit()
    world.download("Amber", 25)
    world.download("Birch", 3, library=world.second)
    world.set_free(30)

    # Amber's 25 go to this disk, and Birch's 3 pass through it. It is finished in the first
    # library and copied to the second, one to spare: it lies there twice.
    assert search(2) == "no_space"
    world.to("Birch", "cancelled")
    assert search(3) == "no_space"
    assert search(2) == "grabbed"


@pytest.mark.parametrize("where", ["second", "fast"])
def test_a_film_too_big_for_the_disk_it_is_downloaded_to_first_waits(world, search, where):
    inter = getattr(world, where) / ".inter"
    inter.mkdir(exist_ok=True)
    world.client.inter = str(inter)
    world.download("Amber", 5, got=2)
    world.set_free(50)
    world.set_free(8, getattr(world, where))

    assert search(6) == "no_space"
    assert search(5) == "grabbed"


@pytest.mark.parametrize("where", ["fast", "library"])
def test_a_queue_not_begun_takes_no_room_where_it_is_only_downloaded_to(world, search, where):
    disk = getattr(world, where)
    world.client.inter = str(disk / ".inter")
    (disk / ".inter").mkdir(exist_ok=True)
    for library in (world.library, world.second):
        world.set_free(1000, library)
    world.set_free(300, disk)
    world.download("Amber", 600, library=world.second)
    # The client leaves the repair files it has paused out of what is to come.
    queued = replace(world.jobs["Amber"], status=JobStatus.QUEUED, remaining_bytes=550 * UNIT)
    world.jobs["Amber"] = queued
    number = world.download("Birch", 290, library=world.second)

    assert search(20) == "no_space"
    # Begun, and put behind another since.
    write(disk / ".inter" / f"Birch.1080p-GRP.#{number}" / "film.mkv", 1)
    world.jobs["Birch"] = replace(world.jobs["Birch"], status=JobStatus.QUEUED)
    assert search(20) == "no_space"
    world.to("Birch", "cancelled")
    assert search(20) == "grabbed"


@pytest.mark.parametrize("inter", ["", "media"])
def test_a_disk_that_hangs_holds_neither_a_pass_nor_a_search_for_another_disk_up(
    world, search, monkeypatch, inter
):
    if inter:
        world.client.inter = str(world.library / ".inter")
        (world.library / ".inter").mkdir()
    for _ in range(5):
        world.title()
    world.download("Damson", 2, library=world.second)
    world.download("Amber", 2)
    world.set_free(KEEP)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.5)
    freed, waited_out = threading.Event(), []

    def hung(folder):
        if world.disk_of(folder) == world.second:
            waited_out.append(freed.wait(20) or "in full")
        return world.usage(folder)

    monkeypatch.setattr(unwritten, "_usage", hung)
    try:
        assert world.evicts() == 2
        # Beside Amber's 2 and Damson's, which is written here first, what is downloaded to here
        # lies here twice while it is unpacked.
        world.set_free(14 if inter else 9)
        assert search(6) == "no_space"
        assert search(5) == "grabbed"
        assert not waited_out
    finally:
        freed.set()


def test_a_hung_delete_folder_does_not_keep_titles_on_the_other_disks(world, monkeypatch):
    from mediaman.platform.storage import _delete_roots

    world.title()
    world.set_free(KEEP - 1)
    monkeypatch.setattr(disk_reads, "_DEADLINE_SECONDS", 0.2)
    freed, waited_out = threading.Event(), []
    isdir, validated = os.path.isdir, _delete_roots._validate_single_root

    def hung(path):
        if str(path) == str(world.second):
            waited_out.append(freed.wait(10) or "in full")

    monkeypatch.setattr(os.path, "isdir", lambda path: hung(path) or isdir(path))
    monkeypatch.setattr(
        _delete_roots, "_validate_single_root", lambda path: hung(path) or validated(path)
    )
    try:
        assert world.evicts() == 1
        assert not waited_out
    finally:
        freed.set()


def test_a_download_that_moves_on_while_it_is_measured_keeps_its_whole_room(
    world, search, monkeypatch
):
    world.download("Amber", 5)
    world.to("Amber", "queued")
    world.set_free(7)
    parts = unwritten._parts

    def meanwhile(looks):
        world.to("Amber", "downloading")
        return parts(looks)

    monkeypatch.setattr(unwritten, "_parts", meanwhile)

    assert search(3) == "no_space"


# --- Any order of things -------------------------------------------------------------------------


class _Going:
    """One download on its way, as the steps still to be done for it, each on real files:
    ``grow`` a file by so many units, ``move`` or ``delete`` one, and what the engine records."""

    def __init__(self, ref: str, library: Path, units: int) -> None:
        self.ref, self.library, self.units = ref, library, units
        self.todo: list[list] = []
        #: Whether it waits for a person, and so claims its room but moves nothing.
        self.waits = False


class Simulation:
    """Downloads of every kind, driven at random, and what they truly still need of each disk,
    worked out from the steps left and never from what mediaman measures."""

    def __init__(self, world: World, dice: random.Random, monkeypatch) -> None:
        self.world, self.dice = world, dice
        self.on: dict[str, _Going] = {}
        self.copying: dict[Path, str] = {}
        self.library_of: dict[Path, tuple[Path, int]] = {}
        #: Files of titles that a title too new to go tracks as well.
        self.shared: list[Path] = []
        #: What the download client has still to delete of each cancelled download.
        self.left: dict[str, list[Path]] = {}
        self.client = client = world.client
        monkeypatch.setattr(world.engine, "take_back", self.take_back)
        base = world.fast.parent
        where = dice.choice(["", "fast", "media", "beside"])
        self.inter = base / where / ".inter" if where else None
        if self.inter:
            self.inter.mkdir()
            client.inter = str(self.inter)
            if dice.random() < 0.4:
                client.inter, client.hidden = "/not/here", self.inter
                client.tells = dice.random() < 0.7
        client.dests = {
            "mm-movies": world.inside,
            "mm-films": world.outside,
            "mm-tv": world.beside / "mm-tv",
            "mm-anime": world.second / ".mediaman-incoming" / "mm-anime",
        }
        for path in client.dests.values():
            path.mkdir(parents=True, exist_ok=True)

    def mount(self, path: Path) -> Path:
        tops = (top for tops in self.world.disks.values() for top in tops)
        return next(top for top in tops if path.is_relative_to(top))

    def __str__(self) -> str:
        uses = self.world.engine.still_to_write()
        return f"left {[(g.ref, g.todo) for g in self.on.values()]}, measured {uses}"

    # --- what happens

    def begin(self) -> None:
        world, dice = self.world, self.dice
        ref, units = f"New {len(world.downloads)}", dice.randint(1, 8)
        library = dice.choice([world.library, world.library, world.second])
        category = dice.choice(list(self.client.dests))
        number = world.download(ref, units, library=library, category=category)
        if dice.random() < 0.3:
            film = "SELECT title_id FROM engine_grabs WHERE tracking_id = ?"
            ((film,),) = world.conn.execute(film, (ref,)).fetchall()
            store.record_movie_file(world.conn, film, "gone.mkv", ISO, size_bytes=0)
            world.conn.execute(
                "UPDATE engine_grabs SET origin = 'upgrade', asked = 0 WHERE tracking_id = ?",
                (ref,),
            )
            world.conn.commit()
        going = self.on[ref] = _Going(ref, library, units)
        name = f"{ref}.1080p-GRP"
        folder = self.client.dests[category] / name
        first = self.inter / f"{name}.#{number}" if self.inter else folder
        archived, film = dice.random() < 0.5, folder / "film.mkv"
        got = first / ("film.rar" if archived else "film.mkv")
        steps: list[list] = [["grow", got, units, "archive" if archived else "download"]]
        if archived:
            steps += [["grow", folder / "_unpack" / "film.mkv", units, ""]]
            steps += [["move", folder / "_unpack" / "film.mkv", film], ["delete", got]]
        elif self.inter and self.mount(got) == self.mount(folder):
            steps += [["move", got, film]]
        elif self.inter:
            steps += [["grow", film, units, ""], ["delete", got]]
        steps += [["record", "completed"]]
        into = library / dice.choice(["Shared", "Shared", "Shared", ref])
        target = into / f"{ref} 0.mkv"
        if self.mount(folder) == library:
            steps += [["move", film, target]]
        else:
            part = into / f".mediaman-part-{number:08d}"
            steps += [["plan", film, target], ["room", target], ["grow", part, units, ""]]
            steps += [["move", part, target], ["delete", film]]
        going.todo = [*steps, ["record", "imported"]]

    def go_on(self) -> None:
        moving = [going for going in self.on.values() if not going.waits]
        if self.world.client is None:
            moving = [going for going in moving if ["record", "completed"] not in going.todo]
        if moving:
            self._step(self.dice.choice(moving))

    def _step(self, going: _Going) -> None:
        world, step = self.world, going.todo[0]
        kind, what = step[0], step[1]
        if kind == "grow":
            free = max(world.free(what) // UNIT, 0)
            # A copy is slow, so others come to wait beside it.
            most = 2 if PART[:15] in what.name else 6
            units = min(self.dice.randint(1, most), step[2], free)
            if units:
                write(what, units)
            step[2] -= units
            if step[3] and going.ref in world.jobs:
                job = world.jobs[going.ref]
                world.jobs[going.ref] = replace(job, remaining_bytes=step[2] * UNIT)
            if step[2]:
                return
        elif kind == "move":
            step[2].parent.mkdir(exist_ok=True)
            what.rename(step[2])
            if what.parent.name == "_unpack":
                what.parent.rmdir()
            if self.copying.get(going.library) == going.ref:
                del self.copying[going.library]
                world.conn.execute(
                    "UPDATE engine_import_steps SET step = 'verified' WHERE grab_id = ?",
                    (world.downloads[going.ref],),
                )
        elif kind == "delete":
            what.unlink()
        elif kind == "record":
            world.to(going.ref, what)
        elif kind == "plan":
            world.conn.execute(
                "INSERT INTO engine_import_steps (grab_id, source_path, target_path, step,"
                " updated_at) VALUES (?, ?, ?, 'transferring', ?)",
                (world.downloads[going.ref], str(what), str(step[2]), ISO),
            )
            step[2].parent.mkdir(exist_ok=True)
            world.to(going.ref, "importing")
        elif self.copying.get(going.library):
            return  # one copy at a time on a disk
        elif world.free(what) < (going.units + 1) * UNIT:
            # Now and then the client has since taken back that it is finished.
            why = NO_ROOM if self.dice.random() < 0.7 else f"{NOT_FINISHED} (par FAILURE)"
            world.to(going.ref, "held", why)
            return
        else:
            self.copying[going.library] = going.ref
            world.to(going.ref, "importing")
        going.todo.pop(0)
        if not going.todo:
            del self.on[going.ref]

    def _files(self, going: _Going) -> list[Path]:
        name = f"{going.ref}.1080p-GRP"
        tops = [*self.client.dests.values(), *([self.inter] if self.inter else [])]
        found = [f for top in tops for f in top.glob(f"{name}*")]
        return found + [step[1] for step in going.todo if PART[:15] in str(step[1])]

    def _drop(self, going: _Going) -> None:
        for path in self._files(going):
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)
        self.copying = {k: v for k, v in self.copying.items() if v != going.ref}
        del self.on[going.ref]

    def cancel(self) -> None:
        if self.on:
            going = self.dice.choice(list(self.on.values()))
            self.world.to(going.ref, self.dice.choice(["cancelled", "failed"]))
            self._stop(going)

    def take_back(self, ref: str) -> bool:
        taken = allowance.take_back(self.world.conn, ref, self.world.now)
        if taken:
            self._stop(self.on[ref])
        return taken

    def _stop(self, going: _Going) -> None:
        """The client deletes what is there of a cancelled download: at once, some time later, or
        never."""
        files = [path for path in self._files(going) if PART[:15] not in str(path)]
        if self.world.client is not None and self.dice.random() < 0.4:
            files = []
        away = [path.rename(path.with_name(f"kept {path.name}")) for path in files if path.exists()]
        self._drop(going)
        self.left[going.ref] = [path.rename(path.with_name(path.name[5:])) for path in away]
        if not away:
            self.world.taken_out[going.ref] = "gone"

    def delete(self) -> None:
        """The client deletes some of what it has left of a cancelled download."""
        late = [ref for ref, paths in self.left.items() if paths]
        if late and self.world.client is not None:
            ref = self.dice.choice(late)
            shutil.rmtree(self.left[ref].pop())
            if not self.left[ref]:
                self.world.taken_out[ref] = "gone"

    def refuse(self) -> None:
        if late := [ref for ref, paths in self.left.items() if paths]:
            ref = self.dice.choice(late)
            self.world.taken_out[ref] = "refused"
            del self.left[ref]

    def outage(self) -> None:
        self.world.client = None if self.world.client else self.client

    def lose(self) -> None:
        """The client drops a download, its files with it, and says nothing of it."""
        early = [g for g in self.on.values() if ["record", "completed"] in g.todo]
        if early:
            going = self.dice.choice(early)
            self._drop(going)
            self.world.to(going.ref, "held", MISSING)

    def puzzle(self) -> None:
        """A finished download waits for a person."""
        done = [g for g in self.on.values() if g.todo[0][0] == "plan"]
        if done:
            going = self.dice.choice(done)
            going.waits = True
            self.world.to(going.ref, "held", UNREAD_RUNTIME)

    def solve(self) -> None:
        for going in self.on.values():
            if going.waits:
                going.waits = False
                self.world.to(going.ref, "completed")

    def fill(self) -> None:
        library = self.dice.choice([self.world.library, self.world.second])
        free = max(self.world.free(library) // UNIT, 0)
        write(library / "other.bin", min(self.dice.randint(1, 3), free))

    def clear(self) -> None:
        (self.dice.choice([self.world.library, self.world.second]) / "other.bin").unlink(
            missing_ok=True
        )

    def title(self) -> None:
        library = self.dice.choice([self.world.library, self.world.second])
        free = max(self.world.free(library) // UNIT, 0)
        if units := min(self.dice.randint(1, 3), free):
            film = self.world.title(units, library)
            self.library_of[film] = (library, units)
            if free > units and self.dice.random() < 0.3:
                number = self.world.titles
                shared = self.world.listed(film.with_name(f"shared {number}.mkv"), 1)
                self.shared.append(shared)
                tracks(self.world.conn, shared.name, shared)
                tracks(self.world.conn, f"old{number}", film, shared)

    def half_evict(self) -> None:
        if self.world.free() > 3 * UNIT:
            self.world.half_evicted(2)

    def settle(self) -> None:
        self.world.ghosts = dict.fromkeys(self.world.ghosts, 0)

    def restart(self) -> None:
        forget_the_process()
        for going in self.on.values():
            if going.ref in self.copying.values():
                if going.todo[0][0] == "grow":
                    going.todo.pop(0)
                _, part, target = going.todo[0]
                going.todo[:0] = [["room", target], ["grow", part, going.units, ""]]
        self.copying.clear()
        Importer(lambda: self.world.conn, clock=lambda: ISO).sweep_copies()

    # --- what is true

    def short(self, disk: Path, *, foreseen: bool = False) -> int:
        """The bytes *disk* lacks: for its keep-free amount once all is done, or for a download
        to be written at all. *foreseen* leaves out that what is still to be downloaded, only to
        be unpacked or copied from there, will lie beside what is made of it."""
        world = self.world
        after, most = 0, 0
        for going in self.on.values():
            now, top = 0, 0
            grown: dict[Path, int] = {}
            passing = {step[1] for step in going.todo if step[0] == "delete"}
            for step in going.todo:
                kind, path = step[0], step[1]
                here = kind != "record" and world.disk_of(path) == disk
                if kind == "grow":
                    to_come = step[2] * UNIT if here else 0
                    top = max(top, now + to_come)
                    if foreseen and step[3] and path in passing:
                        continue
                    grown[path] = grown.get(path, 0) + step[2] * UNIT
                    now += to_come
                elif kind == "room" and here:
                    top = max(top, now + (going.units + 1) * UNIT)
                elif kind == "move":
                    grown[step[2]] = self._size(path) + grown.get(path, 0)
                elif kind == "delete" and here and not going.waits:
                    now -= self._size(path) + grown.get(path, 0)
            # One whose turn to be copied has not come is looked at again when it does.
            behind = going.todo[0][0] == "room" and going.library in self.copying
            after, most = after + now, max(most, 0 if foreseen and behind else top)
        free = world.free(disk) + sum(
            self._size(file)
            for paths in self.left.values()
            for path in paths
            if world.disk_of(path) == disk
            for file in path.rglob("*")
            if file.is_file()
        )
        return max(KEEP * UNIT + after - free - world.ghosts[disk], most - free, 0)

    @staticmethod
    def _size(path: Path) -> int:
        return path.stat().st_blocks * 512 if path.exists() else 0


@pytest.mark.parametrize("seed", range(2))
def test_whatever_happens_no_title_goes_that_was_not_needed_and_none_waits_untold(
    world, monkeypatch, seed
):
    """No title goes from a disk that the space on its way there is enough for, whether late, of
    what a running download has there or of a stopped one the client has yet to delete; none goes
    for a download that the titles which may go cannot make all the room for; and no more go than
    it takes."""
    dice = random.Random(seed)
    sim = Simulation(world, dice, monkeypatch)
    libraries = (world.library, world.second)
    for _ in range(14):
        sim.title()
    for library in libraries:
        world.set_free(KEEP + dice.randint(2, 8), library)
    playing = run._Pass.playing
    there: list[Path] = []
    short: dict[Path, int] = {}

    def gone() -> dict[Path, int]:
        found = dict.fromkeys(libraries, 0)
        for path in there:
            if not path.exists():
                library, units = sim.library_of[path]
                found[library] += units * UNIT
        return found

    def look() -> None:
        """Note the most each disk has been short of since the pass began."""
        for library, bytes_ in gone().items():
            short[library] = max(short.get(library, 0), bytes_ + sim.short(library))

    def playing_meanwhile(self):
        if dice.random() < 0.3:
            went_for.clear()
            dice.choice([sim.go_on, sim.go_on, sim.cancel])()
            look()
        return playing(self)

    evict = run._Pass.evict

    late: set[Path] = set()
    #: The bytes of the title that went last from each disk.
    last: dict[Path, int] = {}
    #: The disks titles went from this pass, each with the download they went for.
    went_for: set[tuple[str, str]] = set()

    def evict_late(self, candidate, detail, disk):
        """Now and then the space of what goes is not back at once."""
        library, units = sim.library_of[Path(candidate.paths[0])]
        freed = evict(self, candidate, detail, disk)
        went_for.add((str(library), detail.removeprefix("for:")))
        if freed:
            last[library] = units * UNIT
        if freed and dice.random() < 0.4:
            world.ghosts[library] += freed
            late.add(library)
        return freed

    monkeypatch.setattr(run._Pass, "evict", evict_late)

    def passes() -> dict[Path, int]:
        there[:] = [path for path in sim.library_of if path.exists()]
        short.clear()
        went_for.clear()
        look()
        world.run_pass()
        for library, title in went_for:
            row = world.conn.execute(
                "SELECT kind, for_title, held FROM eviction_notices WHERE disk_key = ?", (library,)
            ).fetchone()
            kind, named, held = row or ("", "", None)
            waits = [one["title"] for one in json.loads(held or "[]") if one["kind"] == "waiting"]
            assert title not in [*waits, *([named] if kind == "waiting" else [])], str(sim)
        assert all(path.exists() for path in sim.shared)
        return gone()

    often = [sim.go_on] * 9 + [sim.begin] * 3
    rare = [
        sim.cancel, sim.lose, sim.puzzle, sim.fill, sim.clear, sim.title, sim.title,
        sim.half_evict, sim.settle, sim.restart, sim.solve, sim.outage, sim.delete, sim.delete,
        sim.refuse,
    ]  # fmt: skip
    for turn in range(60):
        happened = dice.choice(often + rare)
        happened()
        world.now += timedelta(minutes=1)
        if turn % 9 == 8:
            sim.settle()
        monkeypatch.setattr(run._Pass, "playing", playing_meanwhile)
        went = passes()
        monkeypatch.setattr(run._Pass, "playing", playing)
        said = f"{turn} {happened.__name__}: {went} went, {short} short, {sim}"
        for library in libraries:
            assert not went[library] or short[library], said
            # Without the last of them the disk was still short.
            assert not went[library] or went[library] - last[library] < short[library], said
            told = world.notice(str(library)) or world.notice(run.CANNOT_TELL_KEY)
            # What other programs write can hide late space, never what came back at once.
            assert library in late or told is None or told[0] != "stopped", said
        passes()
        for library in libraries:
            told = world.notice(str(library)) or world.notice(run.CANNOT_TELL_KEY)
            assert told or not sim.short(library, foreseen=True), said

    world.client = sim.client
    while any(sim.left.values()):
        sim.delete()
    sim.settle()
    sim.solve()
    world.playing = frozenset()
    world.now += timedelta(hours=1)
    for _ in range(400):
        if not sim.on:
            break
        sim.go_on()
        world.now += timedelta(minutes=1)
        if dice.random() < 0.2:
            passes()
    passes()
    assert not any(passes().values())
    told = [world.notice(key) for key in (*map(str, libraries), run.CANNOT_TELL_KEY)]
    # One that cannot land waits for room that no title is left to make.
    assert not sim.on or any(told), str(sim)
    for library in libraries:
        assert not sim.short(library) or any(told)


def _second(world, monkeypatch, away: str | None) -> None:
    """The second library's disk is there, or it is *away* for this reason."""
    # Read as the evictor reads it, and as the engine does.
    monkeypatch.setattr(
        run,
        "library_disks",
        lambda conn: [
            world.library_disk(world.library),
            replace(world.library_disk(world.second), trusted=not away, reason=away),
        ],
    )
    monkeypatch.setattr(presence, "away", lambda conn: [str(world.second)] if away else [])


def _lies_on_the_way(world, monkeypatch) -> None:
    """Ten units of a download for the second library lie on the first one's disk, all it is
    short of; and there are titles that could go."""
    for _ in range(20):
        world.title()
    world.download("Amber", 10, library=world.second, got=10)
    write(world.folder("Amber") / "film.mkv", 10)
    world.set_free(KEEP - 10)
    _second(world, monkeypatch, None)


EMPTY = "the folder is empty"


@pytest.mark.parametrize("reason", [NO_ANSWER, EMPTY], ids=["misses a look", "unplugged"])
def test_what_leaves_for_another_disk_still_counts_while_that_disk_is_away_for_a_few_looks(
    world, monkeypatch, reason
):
    _lies_on_the_way(world, monkeypatch)
    assert world.evicts() == 0

    _second(world, monkeypatch, reason)
    for _ in range(3):
        world.now += timedelta(minutes=1)
        assert world.evicts() == 0
    _second(world, monkeypatch, None)
    assert world.evicts() == 0


def test_nothing_goes_for_what_was_never_measured_as_the_disk_it_leaves_for_is_away(
    world, monkeypatch
):
    _lies_on_the_way(world, monkeypatch)
    _second(world, monkeypatch, NO_ANSWER)
    monkeypatch.setattr(unwritten, "still_to_write", lambda *_: {"Amber": None})
    assert world.evicts() == 0

    # More than the download can hold is short for another reason.
    world.set_free(KEEP - 13)
    assert world.evicts() == 3


def test_room_is_made_for_what_a_disk_away_for_a_whole_day_keeps_on_another(world, monkeypatch):
    _lies_on_the_way(world, monkeypatch)
    assert world.evicts() == 0
    _second(world, monkeypatch, EMPTY)

    went = []
    for _ in range(26):
        went.append(world.evicts())
        world.now += timedelta(minutes=59)

    assert sum(went) == 10 and went.index(10) == 25


def test_two_missed_looks_a_day_apart_are_no_disk_away_for_a_day(world, monkeypatch):
    _lies_on_the_way(world, monkeypatch)
    assert world.evicts() == 0
    _second(world, monkeypatch, NO_ANSWER)
    assert world.evicts() == 0

    world.now += timedelta(days=2)  # nobody looked meanwhile
    assert world.evicts() == 0


def test_the_hours_mediaman_is_off_neither_count_as_a_disk_away_nor_begin_them_anew(
    world, monkeypatch
):
    _lies_on_the_way(world, monkeypatch)
    assert world.evicts() == 0
    _second(world, monkeypatch, EMPTY)

    def looks(hours: int) -> int:
        went = 0
        for _ in range(hours):
            world.now += timedelta(hours=1)
            went += world.evicts()
        return went

    assert world.evicts() == 0
    assert looks(14) == 0
    world.now += timedelta(hours=9)  # off for the night
    assert looks(10) == 0  # the first of them ends the night
    assert looks(1) == 10


def test_a_look_the_engine_alone_missed_costs_no_title(world, monkeypatch):
    """The evictor found the disk the download lies on, the engine's own look at it did not."""
    _lies_on_the_way(world, monkeypatch)
    assert world.evicts() == 0

    monkeypatch.setattr(presence, "away", lambda conn: [str(world.library)])
    assert world.evicts() == 0
    monkeypatch.setattr(presence, "away", lambda conn: [])
    assert world.evicts() == 0


def test_what_a_download_for_an_absent_disk_still_writes_on_another_is_not_free_for_a_new_one(
    world, monkeypatch
):
    world.set_free(100)
    world.download("Amber", 10, library=world.second, got=4)
    write(world.folder("Amber") / "film.mkv", 4)
    monkeypatch.setattr(unwritten, "free_on", world.free)
    _second(world, monkeypatch, None)
    there = space.Rooms(world.conn).into(str(world.library), "movie")

    _second(world, monkeypatch, EMPTY)
    assert space.Rooms(world.conn).into(str(world.library), "movie") <= there


def test_a_disk_that_is_away_neither_makes_room_on_another_nor_costs_it_a_title(world, monkeypatch):
    for _ in range(20):
        world.title()
    world.set_free(KEEP + 10)
    world.download("Amber", 10, library=world.second)
    _second(world, monkeypatch, None)
    assert world.evicts() == 0
    # A title went from the other disk just now.
    gone = world.title(5, world.second)
    removed.note_removal(world.conn, str(gone), 5 * UNIT)
    gone.unlink()
    world.set_free(KEEP - 3)
    _second(world, monkeypatch, EMPTY)

    assert world.evicts() == 3
    assert world.evicts() == 0


@pytest.mark.parametrize("on_its_way", [False, True], ids=["", "with a download for it"])
def test_copies_are_not_looked_for_at_every_pass_while_another_disk_is_away(
    world, search, monkeypatch, on_its_way
):
    world.conn.execute("UPDATE settings SET value = 'true' WHERE key = 'evict_only_recoverable'")
    world.conn.commit()
    asked = []

    def check(conn, media_id, **_):
        asked.append(media_id)
        return CopyResult(False)

    monkeypatch.setattr(run, "check_now", check)
    for _ in range(20):
        world.title()
    world.title(1, world.second)
    world.download("Amber", 15)
    if on_its_way:
        world.download("Birch", 5, library=world.second)
    world.set_free(KEEP)

    def passes(count: int) -> int:
        asked.clear()
        for _ in range(count):
            world.now += timedelta(seconds=30)
            run.run_eviction(
                world.conn, "secret", now=world.now, read_sessions=lambda: [],
                read_libraries=lambda: world.plex,
            )  # fmt: skip
        return len(asked)

    _second(world, monkeypatch, NO_ANSWER)
    once = passes(2)  # the second tells of it
    assert world.notice(str(world.second))[0] == "untrusted"
    assert passes(8) == 0 and once

    _second(world, monkeypatch, None)
    passes(1)
    assert world.notice(str(world.second)) is None
