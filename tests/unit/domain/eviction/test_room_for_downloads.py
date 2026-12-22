"""No title goes for a byte a download has already written, or will never write: passes over real
files, with free space read from what those files take up."""

from __future__ import annotations

import json
import os
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import current, state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.fake import FakeEngine
from mediaman.domain.engine.importing.run import NOT_PLACED, Importer
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import reads, unwritten
from mediaman.domain.eviction import run
from mediaman.domain.eviction.disks import LibraryDisk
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

    def still_to_write(self):
        w = self.world
        return unwritten.still_to_write(w.conn, w.jobs, lambda: w.categories, PathMapper([]))


class World:
    """A library disk and a fast disk. *client* is where the download client leaves what it has
    finished: inside the library, or on the fast disk, from where an import copies."""

    def __init__(self, conn, base: Path) -> None:
        self.conn = conn
        self.library, self.fast = base / "media", base / "fast"
        self.inside = self.library / ".mediaman-incoming" / "mm-movies"
        self.outside = self.fast / "mm-films"
        for folder in (self.inside, self.outside):
            folder.mkdir(parents=True)
        (self.library / "keep.txt").write_text("x")
        self.categories: list[ClientCategory] | None = [
            ClientCategory("mm-movies", str(self.inside)),
            ClientCategory("mm-films", str(self.outside)),
        ]
        self.jobs: dict[str, DownloadJob] = {}
        self.engine = _Engine(now=NOW)
        self.engine.world = self
        self.root = store.add_root_folder(conn, "movie", str(self.library), ISO)
        self.capacity = self.titles = 0
        self.downloads: dict[str, int] = {}

    def used(self) -> int:
        found = 0
        for folder, _, files in os.walk(self.library):
            found += sum(os.lstat(os.path.join(folder, f)).st_blocks * 512 for f in files)
        return found

    def free(self, _folder: str = "") -> int:
        return self.capacity - self.used()

    def set_free(self, units: int) -> None:
        self.capacity = self.used() + units * UNIT

    def title(self, units: int = 1) -> Path:
        self.titles += 1
        n = self.titles
        path = self.library / f"Old {n}" / "film.mkv"
        write(path, units)
        insert_media_item(
            self.conn,
            id=f"old{n}",
            plex_rating_key=f"old{n}",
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

    def download(self, ref: str, units: int, *, copied: bool = False) -> int:
        """A download of *units* the client has just begun; *copied* is one it finishes on the
        fast disk."""
        conn = self.conn
        number = 1000 + conn.execute("SELECT COUNT(*) FROM engine_movies").fetchone()[0]
        movie = store.add_movie(conn, tmdb_id=number, title=ref, now=ISO)
        store.set_title_path(conn, "movie", movie, self.root, ref)
        grab = state.begin_grab(
            conn, tracking_id=ref, kind="movie", title_id=movie, movie_id=movie,
            release_title=f"{ref}.1080p-GRP", origin="press", now=ISO, size_bytes=units * UNIT,
        )  # fmt: skip
        self.downloads[ref] = grab
        self.jobs[ref] = DownloadJob(
            client_id=str(grab), tracking_id=ref, name=f"{ref}.1080p-GRP",
            status=JobStatus.DOWNLOADING, category="mm-films" if copied else "mm-movies",
            total_bytes=units * UNIT, remaining_bytes=1, in_history=False,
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

    def imports(self, ref: str, sizes: list[int], *, error: str | None = None) -> list[Path]:
        """*ref* has finished on the fast disk, a file of each of *sizes*; its import, planned,
        has them all to copy. Returns where they go."""
        targets = []
        for n, units in enumerate(sizes):
            source = self.outside / f"{ref}.1080p-GRP" / f"{n}.mkv"
            write(source, units)
            targets.append(self.library / ref / f"{n}.mkv")
            targets[-1].parent.mkdir(exist_ok=True)
            self.conn.execute(
                "INSERT INTO engine_import_steps (grab_id, source_path, target_path, step, error,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (self.downloads[ref], str(source), str(targets[-1]),
                 "failed" if error else "transferring", error, ISO),
            )  # fmt: skip
        self.to(ref, "held" if error else "importing", error)
        return targets

    def evicts(self) -> int:
        """The units one pass evicts."""
        before = self._evicted()
        run._last_in_full = None
        assert run.run_eviction(
            self.conn,
            "secret",
            now=NOW,
            read_sessions=lambda: [],
            read_libraries=lambda: {"1": "movie"},
            sleep=lambda s: None,
        )
        return self._evicted() - before

    def _evicted(self) -> int:
        (found,) = self.conn.execute(
            "SELECT COALESCE(SUM(evicted_bytes), 0) FROM eviction_days"
        ).fetchone()
        return found // UNIT

    def notice(self, key: str):
        return self.conn.execute(
            "SELECT kind, detail, need_bytes FROM eviction_notices WHERE disk_key = ?", (key,)
        ).fetchone()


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
        "32 20 0:53 / {base}/fast rw - ext4 /dev/two rw",
    )
    found = World(conn, Path(base))
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(found.library))
    monkeypatch.setattr(current, "_published", [found.engine])
    monkeypatch.setattr(run, "_last_in_full", None)
    monkeypatch.setattr(run, "GB", UNIT)
    monkeypatch.setattr(run, "ROOM_MARGIN", 0)
    monkeypatch.setattr(run, "_SLACK", 0)
    monkeypatch.setattr(run, "_free_now", found.free)
    library = str(found.library)
    monkeypatch.setattr(
        run,
        "library_disks",
        lambda conn: [LibraryDisk(library, ("1",), (library,), 10**12, found.free(), True)],
    )
    insert_settings(
        conn,
        plex_libraries='["1"]',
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

    def writing(self, candidate, detail):
        write(world.folder("Amber") / "film.mkv", 1)
        return evict(self, candidate, detail)

    monkeypatch.setattr(run._Pass, "evict", writing)

    assert world.evicts() == 8
    assert world.evicts() == 0


def test_a_download_cancelled_while_a_title_is_checked_costs_no_title(world, monkeypatch):
    world.title()
    world.title()
    world.set_free(KEEP)
    world.download("Amber", 2)
    plays = run._Pass.plays

    def cancelling(self, candidate):
        world.to("Amber", "cancelled")
        return plays(self, candidate)

    monkeypatch.setattr(run._Pass, "plays", cancelling)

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


def test_the_part_a_killed_copy_left_is_removed_at_start_so_its_room_is_not_made_twice(world):
    for _ in range(10):
        world.title()
    world.set_free(KEEP + 10)
    world.download("Amber", 10, copied=True)
    (target,) = world.imports("Amber", [10])
    write(target.parent / PART, 7)

    Importer(lambda: world.conn, clock=lambda: ISO).sweep_copies()

    assert not (target.parent / PART).exists()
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

    assert world.engine.still_to_write() == {"Amber": 0, "Birch": 0}
    assert world.evicts() == 0
    assert world.notice(str(world.library)) is None


def test_nothing_goes_for_a_download_the_client_says_nothing_of_and_an_admin_is_told(world):
    world.title()
    world.set_free(KEEP)
    world.download("Amber", 10)
    world.categories = None

    assert world.evicts() == 0
    kind, detail, _ = world.notice(run.CANNOT_TELL_KEY)
    assert kind == "cannot_tell" and detail.startswith("Amber: ")


@pytest.mark.parametrize("seed", range(2))
def test_a_pass_never_evicts_past_what_is_short_by_more_than_one_title(world, monkeypatch, seed):
    dice = random.Random(seed)
    left: dict[str, int] = {}
    writes: dict[str, Path] = {}
    ballast = world.library / "other.bin"
    for _ in range(12):
        world.title(dice.randint(1, 3))
    world.set_free(KEEP + 6)

    def begin():
        ref, units = f"New {len(world.downloads)}", dice.randint(1, 8)
        copied = dice.random() < 0.5
        world.download(ref, units, copied=copied)
        left[ref] = units
        writes[ref] = world.folder(ref) / "_unpack" / "film.mkv"
        if copied:
            (target,) = world.imports(ref, [units])
            writes[ref] = target.parent / PART

    def go_on():
        if not left:
            return
        ref = dice.choice(list(left))
        units = min(dice.randint(1, 4), left[ref], max(world.free() // UNIT, 0))
        if units:
            write(writes[ref], units)
            left[ref] -= units
        if not left[ref]:
            done = world.library / ref / "0.mkv"
            done.parent.mkdir(exist_ok=True)
            writes[ref].rename(done)
            world.to(ref, "imported")
            del left[ref]

    def cancel():
        if left:
            ref = dice.choice(list(left))
            world.to(ref, "cancelled")
            writes[ref].unlink(missing_ok=True)
            del left[ref]

    def fill():
        write(ballast, min(dice.randint(1, 3), max(world.free() // UNIT, 0)))

    def free():
        ballast.unlink(missing_ok=True)

    def more():
        world.title(dice.randint(1, 3))

    def restart():
        run._unanswered.clear()
        for ref in left:
            if writes[ref].name == PART and writes[ref].exists():
                left[ref] += os.path.getsize(writes[ref]) // UNIT
        Importer(lambda: world.conn, clock=lambda: ISO).sweep_copies()

    plays = run._Pass.plays

    def plays_meanwhile(self, candidate):
        if dice.random() < 0.5:
            dice.choice([go_on, go_on, cancel, free])()
        return plays(self, candidate)

    monkeypatch.setattr(run._Pass, "plays", plays_meanwhile)
    evicted = 0
    for _ in range(30):
        dice.choice([begin, begin, go_on, go_on, go_on, cancel, fill, free, more, restart])()
        short = KEEP + sum(left.values()) - world.free() // UNIT
        gone = world.evicts()
        evicted += gone
        assert gone < max(short, 0) + 3, (short, gone)
        assert gone == 0 or short > 0
        # What the first pass changed on its way may leave a shortage of its own.
        monkeypatch.setattr(run._Pass, "plays", plays)
        world.evicts()
        assert world.evicts() == 0
        monkeypatch.setattr(run._Pass, "plays", plays_meanwhile)
        assert (world.notice(str(world.library)) or ["none"])[0] != "stopped"
    assert evicted
