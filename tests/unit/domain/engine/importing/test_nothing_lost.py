"""No video is lost: random downloads, through import, restarts, drops and evictions."""

from __future__ import annotations

import itertools
import json
import os
import random
import shutil
import sqlite3
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import TitleKey
from mediaman.domain.engine.clients.base import ClientCategory, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.importing import run, select
from mediaman.domain.engine.importing.cleanup import INCOMING
from mediaman.domain.engine.importing.run import Importer, is_not_placed
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.watcher import Watcher
from mediaman.domain.engine.library import store
from mediaman.domain.engine.live import actions
from mediaman.platform.storage import TrackedFilesResult, delete_tracked_files

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp()
LENGTH = 6000.0
KINDS = ("tv", "movies")
_ids = itertools.count()


@dataclass
class _Client:
    """NZBGet as mediaman sees it: a history, category folders and an InterDir."""

    finished: list[DownloadJob] = field(default_factory=list)

    def queue(self):
        return []

    def history(self):
        return list(self.finished)

    def categories(self):
        return [ClientCategory(f"mm-{k}", f"/dl/mm-{k}") for k in KINDS]

    def keep_history_days(self):
        return 7

    def inter_dir(self):
        return "/dl-inter"

    def remove(self, job):
        self.finished.remove(job)


class _Lost(Exception):
    pass


def _incoming(root: Path) -> Path:
    return root / INCOMING


def _downloaded(path: Path) -> bool:
    return INCOMING in path.parts


def _truth(path: Path) -> dict:
    return json.loads(path.read_bytes().split(b"\n", 1)[0])


def _read(path: Path) -> float | None:
    truth = _truth(path)
    if truth["bad"]:
        raise NotAVideo(path)
    return truth["length"]


class _World:
    """One library, its engine and its client. Each file says in its first line what it really
    holds, which mediaman does not look at."""

    def __init__(self, rng: random.Random, conn: sqlite3.Connection, tmp: Path) -> None:
        self.rng, self.conn, self.log = rng, conn, []
        self.root, self.away = tmp / "library", tmp / "away"
        for kind in KINDS:
            _incoming(self.root / kind).joinpath(f"mm-{kind}").mkdir(parents=True)
            (self.root / kind / "Something Else").mkdir()
            (self.away / kind).mkdir(parents=True)
        self.client = _Client()
        self.mapper = PathMapper(
            [(f"/dl/mm-{k}", str(_incoming(self.root / k) / f"mm-{k}")) for k in KINDS]
        )
        self.now = START
        self.busy = False
        self.minutes = rng.choice([None, 100])
        self.may_go: set[int] = set()
        self.landed: dict[int, set[int]] = {}
        self.spared: set[int] = set()
        self.titles: list[tuple[str, int, int, str]] = []
        films = store.add_root_folder(conn, "movie", str(self.root / "movies"), self.iso())
        shows = store.add_root_folder(conn, "tv", str(self.root / "tv"), self.iso())
        # Two films whose releases go by one name, and so land in one folder.
        self.twin = rng.random() < 0.4
        for n in range(2):
            name = rng.choice(["Example Film", "Example Film: Part Two"])
            if n and self.twin:
                name = self.titles[0][3]
            movie = store.add_movie(
                conn, tmdb_id=10 + n, title=name, year=2020, now=self.iso(),
                root_folder_id=films, path=f"Film {n} (2020)",
            )  # fmt: skip
            self.titles.append(("movie", movie, 10 + n, name))
            if rng.random() < 0.6:
                self.old_file(f"movies/Film {n} (2020)/old.mkv", f"film {name}", movie=movie)
        self.show = store.add_series(
            conn, tmdb_id=1, title="Example Show", now=self.iso(), root_folder_id=shows,
            path="Example Show",
        )  # fmt: skip
        self.episodes = {
            (s, e): store.add_episode(conn, self.show, s, e) for s, e in ((1, 1), (1, 2), (2, 1))
        }
        for (s, e), episode in self.episodes.items():
            if rng.random() < 0.5:
                name = f"tv/Example Show/Season {s}/old {e}.mkv"
                self.old_file(name, f"S{s}E{e}", episode=episode)
        self.restart()

    def iso(self) -> str:
        return datetime.fromtimestamp(self.now, UTC).isoformat()

    def restart(self) -> None:
        importer = Importer(
            lambda: self.conn, clock=self.iso, runtime_min=self.minutes, read=_read,
            delete=self.delete,
        )  # fmt: skip

        def hand_over(job, local_path):
            done: Future = Future()
            done.set_result(importer.import_job(job, local_path))
            return done

        self.watcher = Watcher(
            lambda: self.conn, lambda: self.client, self.mapper, hand_over,
            tidy=importer.sweep_leftovers, clock=lambda: self.now,
        )  # fmt: skip

    def delete(self, files, **kw):
        if self.busy:
            return TrackedFilesResult([], 0, [], failed=[(files[0]["path"], "busy")])
        return delete_tracked_files(files, **kw)

    # --- files ------------------------------------------------------------

    def write(self, path: Path, size: int, holds: str, quality: int, **kw) -> int:
        uid = next(_ids)
        truth = {"id": uid, "holds": holds, "quality": quality, "part": 0, "bad": False,
                 "length": LENGTH, "worthless": False, "name": path.name, **kw}  # fmt: skip
        while path.exists():
            path = path.with_name(f"{path.stem}.duplicate{uid}{path.suffix}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((json.dumps(truth) + "\n").encode().ljust(size, b"x"))
        return uid

    def old_file(self, relative: str, holds: str, *, movie=None, episode=None) -> None:
        self.write(self.root / relative, 1500, holds, 7200)
        quality = {"quality_name": "HDTV-720p", "quality_source": "tv", "quality_resolution": 720}
        inside = relative.split("/", 2)[2]
        if movie is not None:
            store.add_movie_file(self.conn, movie, inside, self.iso(), **quality)
        else:
            store.add_episode_file(self.conn, [episode], inside, self.iso(), **quality)

    def on_disk(self) -> dict[int, tuple[Path, dict]]:
        found = {}
        for top in (self.root, self.away):
            for at, _below, names in os.walk(top):
                for name in names:
                    if name != ".mediaman-root":
                        path = Path(at) / name
                        truth = _truth(path)
                        found[truth["id"]] = (path, truth)
        return found

    def cover(self, folder: Path, base: str, holds: str, quality: int) -> set[int]:
        """The files of one film or episode in a download, named *base*, in one of the ways a
        posting may hold it."""
        rng, res = self.rng, quality // 10
        size, end = rng.randint(1000, 2000), f".{res}p"
        styles = ["whole"] * 5 + ["halves"] * 3 + ["bad"]
        if holds.startswith("film"):
            styles.append("titled")
        style = rng.choice(styles)
        put = [(f"{base}{end}.mkv", size, {})]
        if style == "bad":
            put = [(put[0][0], size, {"bad": True})]
        elif style == "titled":
            put = [(f"{base.replace('.2020', '')}.Part.One.2020{end}.mkv", size, {})]
        elif style == "halves":
            marks = [(".cd1", ".cd2"), (".1of2", ".2of2"), (".Part.1", ".Part.2"), ("-a", "-b"),
                     (".pt.one", ".pt.two"), (".Part.I", ".Part.II")]  # fmt: skip
            if self.minutes and holds.startswith("film"):
                marks.append(("1", "2"))
            pair = rng.choice(marks)
            sizes = (size, int(size * rng.uniform(0.6, 1.2)))
            put = [
                (f"{base}{end}{mark}.mkv", part_size,
                 {"part": n, "length": LENGTH / 2, "bad": rng.random() < 0.15})
                for n, (mark, part_size) in enumerate(zip(pair, sizes, strict=True), start=1)
            ]  # fmt: skip
            if rng.random() < 0.3 and pair != ("1", "2") and pair != ("-a", "-b"):
                put.pop(rng.randrange(2))
        if style == "whole":
            if rng.random() < 0.3:
                put.append((f"{base}{end}.duplicate1.mkv", int(size * 0.98), {}))
            if rng.random() < 0.3:
                # The same name and another size: whatever it is, nothing proves it.
                put.append((f"{base}{end}.duplicate9.mkv", int(size * 0.7), {"holds": "a cut"}))
            if rng.random() < 0.3:
                put.append((f"{base}{end}.PROPER.mkv", int(size * rng.uniform(0.6, 1.3)),
                            {"quality": quality + 1}))  # fmt: skip
        if rng.random() < 0.15:
            put = [(name, n, {**kw, "length": None}) for name, n, kw in put]
        return {self.write(folder / name, n, **{"holds": holds, "quality": quality, **kw})
                for name, n, kw in put}  # fmt: skip

    def land(self) -> None:
        """A download is grabbed and NZBGet finishes, or fails, it."""
        rng, conn = self.rng, self.conn
        res = 1080 if self.twin else rng.choice([1080, 2160])
        tracking, kw = f"trk-{next(_ids)}", {}
        if rng.random() < 0.5:
            _kind, movie, _tmdb, title = rng.choice(self.titles)
            base = title.replace(":", "").replace(" ", ".") + ".2020"
            name, category, holds = f"{base}.{res}p.WEB-DL-GRP", "mm-movies", f"film {title}"
            kw = {"kind": "movie", "title_id": movie, "movie_id": movie}
            wanted = {base: holds}
        else:
            of = rng.choice([[(1, 1)], [(1, 2)], [(1, 1), (1, 2)], list(self.episodes)])
            base = "Example.Show.S01E01" if of == [(1, 1)] else "Example.Show.S01"
            name, category = f"{base}.{res}p.WEB-DL-GRP", "mm-tv"
            kw = {
                "kind": "tv",
                "title_id": self.show,
                "episode_ids": [self.episodes[e] for e in of],
            }
            wanted = {f"Example.Show.S{s:02}E{e:02}": f"S{s}E{e}" for s, e in of}
            if len(of) == 1 and rng.random() < 0.3:
                wanted["Example.Show.S01E05"] = "S1E5"  # the pack holds more than is wanted
        evicted = store.is_evicted(
            conn, episode_ids=kw.get("episode_ids", ()), movie_id=kw.get("movie_id")
        )
        if evicted or any(self.better(holds, res * 10) for holds in wanted.values()):
            return  # only an upgrade of what is wanted is ever grabbed
        try:
            grab = state.begin_grab(
                conn, tracking_id=tracking, release_title=name, origin="press", now=self.iso(), **kw
            )
        except state.GrabRefused:
            return
        state.set_grab_state(conn, grab, "queued", self.iso())
        top = self.root / category.removeprefix("mm-")
        folder = _incoming(top) / category / name
        ids: set[int] = set()
        for base, holds in wanted.items():
            ids |= self.cover(folder, base, holds, res * 10)
        beside = {
            "Sample/sample.mkv": {"length": 60.0, "worthless": True},
            "Featurettes/Making.Of.mkv": {"length": 900.0, "worthless": True},
            "Other.Video.mkv": {}, "disc.iso": {}, "film.nrg": {}, "x81hd": {}, ".kept/x.mkv": {},
            "pack.rar": {}, "VIDEO_TS/VTS_01_1.VOB": {},
        }  # fmt: skip
        for extra in rng.sample(sorted(beside), rng.choice([0, 0, 1, 2])):
            ids.add(self.write(folder / extra, 250, "something else", 0, **beside[extra]))
        self.landed[grab] = ids
        status = JobStatus.FAILED if rng.random() < 0.1 else JobStatus.COMPLETED
        if status is JobStatus.FAILED:
            self.may_go |= ids  # the client found it damaged
        self.client.finished.append(DownloadJob(
            client_id=str(grab), tracking_id=tracking, name=name, status=status, category=category,
            total_bytes=9, remaining_bytes=0, in_history=True, output_path=f"/dl/{category}/{name}",
        ))  # fmt: skip

    def better(self, holds: str, than: int) -> bool:
        """Whether what is had of *holds* is as good as a release of quality *than*."""
        return any(
            t["holds"] == holds and t["quality"] >= than and not _downloaded(p)
            for p, t in self.on_disk().values()
        )

    # --- what happens to it -------------------------------------------------

    def poll(self) -> None:
        for _ in range(3):
            self.watcher.poll()
            self.now += 50

    def unmount(self) -> None:
        kind = self.rng.choice(KINDS)
        for entry in list((self.root / kind).iterdir()):
            if entry.name != INCOMING:
                shutil.move(entry, self.away / kind / entry.name)

    def mount(self) -> None:
        for kind in KINDS:
            for entry in list((self.away / kind).iterdir()):
                shutil.move(entry, self.root / kind / entry.name)

    def forget(self) -> None:
        self.client.finished = [j for j in self.client.finished if self.rng.random() < 0.5]

    def toggle_busy(self) -> None:
        self.busy = not self.busy

    def drop(self) -> None:
        going = [r[0] for r in self.conn.execute(
            "SELECT id FROM engine_grabs WHERE state IN ('queued', 'completed', 'held')")]  # fmt: skip
        if not going:
            return
        grab = self.rng.choice(going)
        self.spared.discard(grab)
        jobs = [j for j in self.client.finished if j.client_id == str(grab)]
        actions._stop_grabs(
            self.conn, [grab], self.iso(), "cancelled by request",
            client=self.client, mapper=self.mapper,
        )  # fmt: skip
        name, open_steps = self.conn.execute(
            "SELECT release_title, EXISTS (SELECT 1 FROM engine_import_steps WHERE grab_id = g.id"
            " AND step NOT IN ('done', 'failed')) FROM engine_grabs g WHERE id = ?",
            (grab,),
        ).fetchone()
        alone = (
            self.conn.execute(
                "SELECT COUNT(*) FROM engine_grabs WHERE release_title = ?", (name,)
            ).fetchone()[0]
            == 1
        )
        # One of two downloads in a folder leaves it to the other; the only one takes it along.
        if jobs and alone and not open_steps:
            left = [p for i, (p, _t) in self.on_disk().items() if i in self.landed[grab]]
            if any(map(_downloaded, left)):
                raise _Lost(f"{left} stayed when its download was dropped after {self.log}")

    def evict(self) -> None:
        kind, season = self.rng.choice([("movie", None), ("tv", 1), ("tv", 2)])
        tmdb = self.rng.choice([10, 11]) if kind == "movie" else 1
        # What was kept only for its video goes once nothing of it is wanted, not before.
        for row in self.conn.execute("SELECT * FROM engine_grabs").fetchall():
            if is_not_placed(row["state"], row["last_error"]):
                left = self.conn.execute(
                    "SELECT 1 FROM engine_grab_items i JOIN engine_episodes e"
                    " ON e.id = i.episode_id WHERE i.grab_id = ? AND e.monitored = 1"
                    " AND e.season_number != ?",
                    (row["id"], season),
                ).fetchone()
                (self.spared.add if left else self.spared.discard)(row["id"])
        files = actions.forget_files(
            self.conn, "on", TitleKey(kind, tmdb), season,
            now=datetime.fromtimestamp(self.now, UTC), client=self.client, mapper=self.mapper,
        )  # fmt: skip
        for file in files:
            path = Path(file.path)
            if path.exists():
                self.may_go.add(_truth(path)["id"])
                path.unlink()

    def step(self) -> None:
        act = self.rng.choice(
            [self.poll] * 4 + [self.land] * 3 + [self.restart] * 2
            + [self.unmount, self.mount, self.forget, self.toggle_busy, self.drop, self.evict]
        )  # fmt: skip
        before = self.on_disk()
        self.log.append(act.__name__)
        act()
        # Dropped by a person, or for an eviction: at once, or once an import has stopped.
        cancelled = "SELECT id FROM engine_grabs WHERE state = 'cancelled'"
        for (grab,) in self.conn.execute(cancelled):
            if grab not in self.spared:
                self.may_go |= self.landed[grab]
        self.check(before)

    def check(self, before: dict[int, tuple[Path, dict]]) -> None:
        after = self.on_disk()
        library = [t for p, t in after.values() if not _downloaded(p)]
        if parts := [t for t in library if t["part"]]:
            raise _Lost(f"{parts} in the library after {self.log}")
        had = [t for p, t in after.values() if self.root in p.parents and not _downloaded(p)]
        for uid, (path, truth) in before.items():
            if uid in after or uid in self.may_go or truth["bad"] or truth["worthless"]:
                continue
            if any(t["holds"] == truth["holds"] and t["quality"] >= truth["quality"] for t in had):
                continue
            grabs = [
                tuple(r)
                for r in self.conn.execute(
                    "SELECT id, release_title, state, last_error FROM engine_grabs"
                )
            ]
            raise _Lost(f"{path} ({truth}) is gone after {self.log}, with {grabs}")


#: The seeds each run tries; more, by hand, with NOTHING_LOST_SEEDS.
SEEDS = int(os.environ.get("NOTHING_LOST_SEEDS", "30"))


def test_no_video_is_deleted_unless_the_library_has_it_or_it_is_worthless_or_dropped(
    conn, tmp_path, monkeypatch
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    monkeypatch.setattr(run, "SMALL_BYTES", 200)
    monkeypatch.setattr(select, "SMALL_BYTES", 200)
    for seed in range(SEEDS):
        fresh = sqlite3.connect(":memory:", isolation_level=conn.isolation_level)
        conn.backup(fresh)
        fresh.row_factory = conn.row_factory
        fresh.execute("PRAGMA foreign_keys = ON")
        folder = tmp_path / str(seed)
        try:
            world = _World(random.Random(seed), fresh, folder)
            world.land()
            for _ in range(12):
                world.step()
        except _Lost as lost:
            pytest.fail(f"seed {seed}: {lost}")
        finally:
            fresh.close()
        shutil.rmtree(folder)
