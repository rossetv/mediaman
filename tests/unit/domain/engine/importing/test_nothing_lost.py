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
from mediaman.domain.engine.importing.run import Importer, is_not_placed, kept_folders
from mediaman.domain.engine.importing.sample import NotAVideo
from mediaman.domain.engine.importing.watcher import KEPT_COPIES, Watcher
from mediaman.domain.engine.library import presence, store
from mediaman.domain.engine.live import actions
from mediaman.platform.storage import TrackedFilesResult, delete_tracked_files

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC).timestamp()
MINUTES = {"film": 100, "S1E1": 90, "S1E2": 44, "S2E1": 22, "S1E5": 44}
#: What a name may say, none of which is true or false of the file: that is drawn apart.
MARKS = [".Part.1", ".Part.II", ".1of2", ".cd1", ".DUAL.PT5.1", ".The.Interview", ""]
#: Those that may be part of an episode's title.
TITLED = (".Part.", ".pt.", ".1of2", ".2of2")
POSTINGS = ["", ".PROPER", ".REPACK", ".RERIP", ".REAL.PROPER"]
GROUPS = ["-GRP", "-OTHER", "-SCENE", "-XYZ"]
#: Where each group cuts a film or episode in two: no two groups at the same place, as a half of
#: no telling name that lies alone would else be taken for a second video of the whole.
CUTS = {"-GRP": 0.38, "-OTHER": 0.42, "-SCENE": 0.46}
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

    def news_server_fails(self, since):
        return False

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
    holds, how long it runs and whether that is the whole, which mediaman is not told: the
    lengths, the sizes and the names of the files are drawn apart from each other."""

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
        self.runtimes: dict[str, int | None] = {}
        # What the library began with a file of whose length cannot be read.
        self.unmeasured: set[str] = set()
        self.wrong: set[str] = set()
        # Whose stored runtime is about that of a half.
        self.low: set[str] = set()
        self.expected: dict[int, dict[str, int]] = {}
        self.wanted: dict[int, set[str]] = {}
        self.told: dict[int, list[dict]] = {}
        # Whether lengths no runtime is known for may fail to be read, or be of a short later
        # posting: with both, nothing tells it from the whole beside it.
        self.unread = rng.random() < 0.5
        self.folder: dict[int, Path] = {}
        self.may_go: set[int] = set()
        self.landed: dict[int, set[int]] = {}
        self.spared: set[int] = set()
        self.titles: list[tuple[str, int, int, str]] = []
        films = store.add_root_folder(conn, "movie", str(self.root / "movies"), self.iso())
        shows = store.add_root_folder(conn, "tv", str(self.root / "tv"), self.iso())
        presence.note_seen(conn, run.mark_root)  # as the engine does while it runs
        # Two films whose releases go by one name, and so land in one folder.
        self.twin = rng.random() < 0.4
        for n in range(2):
            name = rng.choice(["Example Film", "Example Film: Part Two"])
            if n and self.twin:
                name = self.titles[0][3]
            movie = store.add_movie(
                conn, tmdb_id=10 + n, title=name, year=2020, now=self.iso(),
                root_folder_id=films, path=f"Film {n} (2020)",
                runtime_minutes=self.stored("film"),
            )  # fmt: skip
            self.titles.append(("movie", movie, 10 + n, name))
            if rng.random() < 0.6:
                self.old_file(f"movies/Film {n} (2020)/old.mkv", f"film {name}", movie=movie)
        self.show = store.add_series(
            conn, tmdb_id=1, title="Example Show", now=self.iso(), root_folder_id=shows,
            path="Example Show",
        )  # fmt: skip
        self.episodes = {
            (s, e): store.add_episode(
                conn, self.show, s, e, runtime_minutes=self.stored(f"S{s}E{e}")
            )
            for s, e in ((1, 1), (1, 2), (2, 1))
        }
        for (s, e), episode in self.episodes.items():
            if rng.random() < 0.5:
                name = f"tv/Example Show/Season {s}/old {e}.mkv"
                self.old_file(name, f"S{s}E{e}", episode=episode)
        self.restart()

    def iso(self) -> str:
        return datetime.fromtimestamp(self.now, UTC).isoformat()

    def stored(self, holds: str) -> int | None:
        """The runtime mediaman knows for it: none, its own, its slot with the adverts, a wrong one
        no video of it comes near, or one so short that a half runs as long."""
        if holds not in self.runtimes:
            true = MINUTES[holds]
            wrong = int(true * self.rng.uniform(2, 3))
            low = int(true * self.rng.uniform(0.35, 0.6))
            stored = self.rng.choice([None, true, true, int(true / 0.72), wrong, low])
            self.runtimes[holds] = stored
            if stored == wrong:
                self.wrong.add(holds)
            if stored == low:
                self.low.add(holds)
        return self.runtimes[holds]

    def restart(self) -> None:
        importer = Importer(lambda: self.conn, clock=self.iso, read=_read, delete=self.delete)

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
        truth = {"id": uid, "holds": holds, "quality": quality, "whole": True, "bad": False, "cut": False,
                 "length": 60.0, "worthless": False, "name": path.name, **kw}  # fmt: skip
        while path.exists():
            path = path.with_name(f"{path.stem}.duplicate{uid}{path.suffix}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((json.dumps(truth) + "\n").encode().ljust(size, b"x"))
        return uid

    def old_file(self, relative: str, holds: str, *, movie=None, episode=None) -> None:
        whole = self.rng.random() < 0.8
        length = self.length(holds) * (1 if whole else self.rng.uniform(0.38, 0.6))
        if self.rng.random() < 0.2:
            length = None
            self.unmeasured.add(holds)
        self.write(self.root / relative, 3000, holds, 7200, length=length, whole=whole)
        quality = {"quality_name": "HDTV-720p", "quality_source": "tv", "quality_resolution": 720}
        inside = relative.split("/", 2)[2]
        if movie is not None:
            store.add_movie_file(self.conn, movie, inside, self.iso(), **quality)
        else:
            store.add_episode_file(self.conn, [episode], inside, self.iso(), **quality)

    def length(self, holds: str) -> float:
        """How long one video of the whole of it runs: not two are cut quite alike."""
        return MINUTES[holds.split(" ")[0]] * 60 * self.rng.uniform(0.99, 1.01)

    def in_library(self, disk: dict[int, tuple[Path, dict]]) -> dict[bool, set[tuple[str, str]]]:
        """Which film or episode the library has a whole (True) or a half (False) of."""
        found: dict[bool, set[tuple[str, str]]] = {True: set(), False: set()}
        for path, truth in disk.values():
            if not _downloaded(path):
                film = path.parent.name if truth["holds"].startswith("film") else ""
                found[truth["whole"]].add((film, truth["holds"]))
        return found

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

    def cover(
        self, folder: Path, base: str, holds: str, quality: int, group: str, had: bool | None
    ) -> set[int]:
        """The files of one film or episode in a download, named *base*, in one of the ways a
        posting may hold it; *had* says that the library has the whole of it, to go by, or
        a half (False)."""
        rng, title = self.rng, holds.split(" ")[0]
        known = self.runtimes.get(title) is not None
        put: list[tuple[str, int, dict]] = []

        def name(mark: str, posting: str = "") -> str:
            return f"{base}{mark}{posting}.{quality // 10}p{rng.choice(GROUPS)}.mkv"

        def add(name: str, share: float, size: int = 0, **kw) -> None:
            """A file that runs *share* of what it holds."""
            length = share * self.length(holds)
            if not kw.get("whole", True) and length < 600:
                kw["worthless"] = True  # no more than a sample
            size = size or rng.randint(1200, 4000)
            # What is a tenth of a bad file is an extra of it, and goes.
            size = min(size, 2900) if kw.get("bad") else size
            put.append((name, size, {"length": length, **kw}))

        def unreadable() -> None:
            for _name, _size, kw in put:
                unread = rng.random() < 0.1 and (known or self.unread)
                kw["length"] = None if unread else kw["length"]

        style = rng.choice(["whole"] * 4 + ["halves"] * 3 + ["bad"] + ["short"] * 3)
        if style == "short" and not (known or (had and not self.unread)):
            style = "whole"
        if style == "bad":
            add(name(rng.choice(MARKS)), 1, bad=True)
        elif style == "short":
            # Alone, under a name that tells nothing.
            shorter = 0 if title in self.wrong else rng.choice([0, 0.2, 0.36])
            add("x81hd.mkv", CUTS[group] - shorter, whole=False)
        elif style == "whole":
            whole, size = name(rng.choice(MARKS)), rng.randint(1200, 4000)
            add(whole, 1, size)
            for share, n in ((0.98, 1), (0.7, 9)):
                # The same name again, and in another size: that may be another cut.
                if rng.random() < 0.3:
                    cut = {} if n == 1 else {"cut": True}
                    add(whole.replace(".mkv", f".duplicate{n}.mkv"), 1, int(size * share), **cut)
            unreadable()
            if rng.random() < 0.4:
                n = rng.randrange(1, len(POSTINGS))
                later = name(rng.choice(MARKS), POSTINGS[n])
                later = rng.choice([later, whole.replace(".mkv", f"{POSTINGS[n]}.mkv")])
                add(later, 1, rng.choice([size, 0]), quality=quality + (2 if n == 4 else 1))
                unreadable()
            if rng.random() < 0.4 and (known or not self.unread):
                add(name("", ".PROPER"), rng.uniform(0.02, 0.55), whole=False)
        else:
            marks = [(".cd1", ".cd2"), (".1of2", ".2of2"), (".Part.1", ".Part.2"),
                     (".pt.one", ".pt.two"), (".Part.I", ".Part.II")]  # fmt: skip
            pair = rng.choice([*marks, ("-a", "-b"), ("vid1", "vid2"), ("xs101-1", "xs101-2")])
            shares = [0.5, 0.5]
            if known:
                # Two discs of a longer cut may each run more than half of the runtime.
                shares = [rng.uniform(0.3, 0.75), rng.uniform(0.3, 0.75)]
            if known and pair not in marks:
                shares = [CUTS[group], 1 - CUTS[group]]
            posting, size = rng.choice(POSTINGS), rng.randint(1200, 4000)
            for mark, share in zip(pair, shares, strict=True):
                # With no runtime to go by, only its name or the other half tells one half.
                bad = rng.random() < 0.15 and (known or pair in marks)
                near = 0 if known else int(size * rng.uniform(0.8, 1.2))
                named = name(mark, posting) if mark[0] in ".-" else f"{mark}.mkv"
                add(named, share, near, whole=False, bad=bad)
            if rng.random() < 0.3 and (known or pair in marks):
                put.pop(rng.randrange(2))
            unreadable()
        named = all(name.startswith(base) for name, _size, _kw in put)
        told = known or had or (style == "whole" and had is None)
        told = (told and title not in self.low) or title != "film"
        if rng.random() < 0.3 and named and told:
            # An extra outside any folder of extras, whose name states the better quality; an
            # episode's is told by its name, but a film's could not be, alone or beside the film
            # where the stored runtime, or the half the library has, is as short.
            length = self.length(holds) * rng.uniform(0.5, 0.85)
            put.append((f"{base}.Making.Of.2160p.BluRay-GRP.mkv", 300,
                        {"length": length, "holds": "something else", "worthless": True}))  # fmt: skip
        return {self.write(folder / name, n, **{"holds": holds, "quality": quality, **kw})
                for name, n, kw in put}  # fmt: skip

    def land(self) -> None:
        """A download is grabbed and NZBGet finishes, or fails, it."""
        rng, conn = self.rng, self.conn
        res = 1080 if self.twin else rng.choice([1080, 2160])
        group = rng.choice(["-GRP", *CUTS])
        if rng.random() < 0.5:
            _kind, movie, _tmdb, title = rng.choice(self.titles)
            base = title.replace(":", "").replace(" ", ".") + ".2020"
            name, category, holds = f"{base}.{res}p.WEB-DL{group}", "mm-movies", f"film {title}"
            kw = {"kind": "movie", "title_id": movie, "movie_id": movie}
            wanted = {base: holds}
        else:
            of = rng.choice([[(1, 1)], [(1, 2)], [(1, 1), (1, 2)], list(self.episodes)])
            base = "Example.Show.S01E01" if of == [(1, 1)] else "Example.Show.S01"
            name, category = f"{base}.{res}p.WEB-DL{group}", "mm-tv"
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

        def fill(folder: Path) -> set[int]:
            ids: set[int] = set()
            for base, holds in wanted.items():
                library, slot = self.in_library(self.on_disk()), (self.film(kw), holds)
                had = slot in library[True] or (False if slot in library[False] else None)
                if holds in self.unmeasured:
                    had = None  # there is no length to go by
                ids |= self.cover(folder, base, holds, res * 10, group, had)
            shortest = min(MINUTES[holds.split(" ")[0]] for holds in wanted.values()) * 60
            beside = {
                "Sample/sample.mkv": {"worthless": True},
                "Featurettes/Making.Of.mkv": {
                    "length": rng.uniform(300, 0.85 * shortest), "worthless": True},
                "Other.Video.mkv": {"length": rng.uniform(700, 1600)}, "disc.iso": {},
                "film.nrg": {}, "x81hd": {}, ".kept/x.mkv": {}, "pack.rar": {},
                "VIDEO_TS/VTS_01_1.VOB": {},
            }  # fmt: skip
            for extra in rng.sample(sorted(beside), rng.choice([0, 0, 1, 2])):
                ids.add(self.write(folder / extra, 300, "something else", 0, **beside[extra]))
            return ids

        asked = {f"S{s}E{e}" for s, e in of} if kw["kind"] == "tv" else {holds}
        status = JobStatus.FAILED if rng.random() < 0.1 else JobStatus.COMPLETED
        self.post(name, category, asked, fill, status, **kw)

    def post(self, name, category, asked, fill, status=JobStatus.COMPLETED, **kw) -> bool:
        """The release *name* is grabbed for *asked*, and its folder filled; False when what it is
        for is on its way already."""
        tracking = f"trk-{next(_ids)}"
        try:
            grab = state.begin_grab(
                self.conn, tracking_id=tracking, release_title=name, origin="press",
                now=self.iso(), **kw,
            )  # fmt: skip
        except state.GrabRefused:
            return False
        state.set_grab_state(self.conn, grab, "queued", self.iso())
        folder = _incoming(self.root / category.removeprefix("mm-")) / category / name
        self.landed[grab], self.folder[grab] = fill(folder), folder
        self.wanted[grab] = asked
        if status is JobStatus.FAILED:
            self.may_go |= self.landed[grab]  # the client found it damaged
        self.client.finished.append(DownloadJob(
            client_id=str(grab), tracking_id=tracking, name=name, status=status, category=category,
            total_bytes=9, remaining_bytes=0, in_history=True, output_path=f"/dl/{category}/{name}",
        ))  # fmt: skip
        return True

    def film(self, kw: dict) -> str:
        """The folder of the film a grab of *kw* is for; none for a show."""
        return f"Film {kw['movie_id'] - self.titles[0][1]} (2020)" if "movie_id" in kw else ""

    def current(self, kw: dict, holds: str) -> int | None:
        """The library's file of what a grab of *kw* has as *holds*."""
        if kw["kind"] == "movie":
            return store.get_movie(self.conn, kw["movie_id"])["file_id"]
        episode = self.episodes.get((int(holds[1]), int(holds[3])))
        return None if episode is None else store.get_episode(self.conn, episode)["file_id"]

    def arrive(self) -> None:
        """A title whose stored runtime is wrong arrives with the first whole video where the
        library has one to go by, and else with the second, each by a group of its own."""
        films = [
            ("film", holds, "mm-movies", {"kind": "movie", "title_id": movie, "movie_id": movie})
            for _kind, movie, _tmdb, title in self.titles
            for holds in [f"film {title}"]
        ]
        shows = [
            (f"S{s}E{e}", f"S{s}E{e}", "mm-tv",
             {"kind": "tv", "title_id": self.show, "episode_ids": [episode]})
            for (s, e), episode in self.episodes.items()
        ]  # fmt: skip
        for title, holds, category, kw in films + shows:
            episodes, movie = kw.get("episode_ids", ()), kw.get("movie_id")
            if title not in self.wrong or store.is_evicted(
                self.conn, episode_ids=episodes, movie_id=movie
            ):
                continue
            if holds in self.unmeasured:
                continue  # with no length to go by at all, a person has to say
            had = self.current(kw, holds)
            for size, group in ((3001, "-NEWEST"), (3002, "-NEWER")):

                def fill(folder, holds=holds, size=size):
                    length = self.length(holds)
                    return {self.write(folder / "x7f3.mkv", size, holds, 30000, length=length)}

                base = f"Example.Show.S0{title[1]}E0{title[3]}"
                if title == "film":
                    base = holds.removeprefix("film ").replace(":", "").replace(" ", ".") + ".2020"
                name = f"{base}.2160p.BluRay.n{next(_ids)}{group}"
                if not self.post(name, category, {holds}, fill, **kw):
                    break
                before = self.on_disk()
                self.poll()
                self.check(before)
                if self.current(kw, holds) != had or self.persons(*self.grabs()[-1][1:]):
                    break
                if (self.film(kw), holds) in self.in_library(before)[True] or group == "-NEWER":
                    raise _Lost(f"{holds} of a wrong runtime never arrives, {self.grabs()}")

    def untold(self, truth: dict) -> bool:
        """Whether nothing tells a half from the whole: the stored runtime is about a half's, how
        long the library's file runs cannot be read, and its name says nothing."""
        return (
            truth["holds"] in self.unmeasured
            and truth["holds"].split(" ")[0] in self.low
            and not any(mark in truth["name"] for mark in MARKS[:4])
        )

    def made_way(self, uid: int, truth: dict, disk: dict[int, tuple[Path, dict]]) -> bool:
        """Whether a file went with a download kept for a person as newer ones of the same film or
        episodes are kept, as many as ever are, one of them with a video of it as good."""
        grabs = {
            grab: ((kind, frozenset(str(items).split(","))), is_not_placed(now, error))
            for grab, kind, now, error, items in self.conn.execute(
                "SELECT g.id, g.kind, g.state, g.last_error, (SELECT"
                " GROUP_CONCAT(COALESCE(i.episode_id, i.movie_id)) FROM engine_grab_items i"
                " WHERE i.grab_id = g.id) FROM engine_grabs g"
            )
        }
        grab = next((g for g in grabs if uid in self.landed.get(g, ())), 0)
        newer = [
            self.landed[g]
            for g, (of, held) in grabs.items()
            if g > grab > 0 and held and of == grabs[grab][0]
        ]
        kept = [disk[i][1] for i in set().union(*newer) & disk.keys()]
        return len(newer) >= KEPT_COPIES and any(
            truth["holds"] in ("something else", t["holds"])
            and (t["whole"], t["quality"]) >= (truth["whole"], truth["quality"])
            for t in kept
        )

    def better(self, holds: str, than: int) -> bool:
        """Whether what is had of *holds* is as good as a release of quality *than*."""
        return any(
            t["holds"] == holds and t["whole"] and t["quality"] >= than and not _downloaded(p)
            for p, t in self.on_disk().values()
        )

    # --- what happens to it -------------------------------------------------

    def poll(self) -> None:
        for grab, state_now, _error in self.grabs():
            # Nothing is expected of one the client itself found damaged.
            if state_now == "queued" and not self.landed.get(grab, set()) <= self.may_go:
                self.expected[grab] = self.sure_of(grab)
        for _ in range(3):
            self.watcher.poll()
            self.now += 50
        for grab, state_now, error in self.grabs():
            if self.persons(state_now, error):
                self.expected.pop(grab, None)
            elif state_now == "imported" or is_not_placed(state_now, error):
                for holds, quality in self.expected.pop(grab, {}).items():
                    if not self.better(holds, quality):
                        raise _Lost(
                            f"the whole {holds} of {grab} ({self.told[grab]}) is not imported"
                            f" ({error}) after {self.log}"
                        )

    def persons(self, state_now: str, error: str | None) -> bool:
        """Whether a download is kept in sight for a person to say which it is of two films of one
        name and year, as the film it was for has a file."""
        same = self.titles[0][3] == self.titles[1][3]
        return same and is_not_placed(state_now, error) and "nothing tells it" in str(error)

    def grabs(self) -> list[tuple[int, str, str]]:
        return [
            tuple(r)
            for r in self.conn.execute("SELECT id, state, last_error FROM engine_grabs").fetchall()
        ]

    def sure_of(self, grab: int) -> dict[str, int]:
        """What the download holds whole by its length alone, whatever the names say, with the
        best quality it is there in. A larger file that cannot be read may be the one meant. One
        that runs as long as the runtime less its adverts may be a part, if its name numbers one
        or another video is there."""
        there = [t | {"size": p.stat().st_size} for p, t in self.on_disk().values()
                 if p.is_relative_to(self.folder[grab])]  # fmt: skip
        self.told[grab] = there
        unread = max((t["size"] for t in there if t["bad"] or not t["length"]), default=0)
        found: dict[str, int] = {}
        names = {t["name"].split(".duplicate")[0].removesuffix(".mkv")
                 for t in there if t["holds"] != "something else"}  # fmt: skip
        for t in there:
            title = t["holds"].split(" ")[0]
            stored = self.runtimes.get(title)
            known = stored is not None and title not in self.wrong | self.low
            if (
                known
                and stored > MINUTES[title]
                and (len(names) > 1 or any(mark in t["name"] for mark in MARKS[:4]))
            ):
                continue
            if t["holds"] in self.unmeasured and any(m in n for m in MARKS[:4] for n in names):
                continue  # beside one named as a part, none takes such a file's place
            if t["holds"] in self.wanted[grab] and t["whole"] and known and t["size"] > unread:
                found[t["holds"]] = max(found.get(t["holds"], 0), t["quality"])
        return found

    def finish(self) -> None:
        """At the end no whole video that was asked for waits without a reason on record."""
        self.mount()
        self.busy = False
        for _ in range(3):
            self.now += 7200
            self.poll()
        # Kept for a video, or by a held download that tells a person why.
        seen = [Path(folder) for folder in kept_folders(self.conn)]
        seen += [self.folder[grab] for grab, now, error in self.grabs() if now == "held" and error]
        disk = self.on_disk()
        for grab, state_now, error in self.grabs():
            if state_now == "cancelled":
                continue
            for uid in (self.landed.get(grab, set()) - self.may_go) & disk.keys():
                path, t = disk[uid]
                asked = t["holds"] in self.wanted[grab] and t["whole"] and not t["bad"]
                if (
                    asked
                    and _downloaded(path)
                    and not self.better(t["holds"], t["quality"])
                    and not any(path.is_relative_to(folder) for folder in seen)
                ):
                    raise _Lost(
                        f"{path} waits unseen, its grab {grab} {state_now} ({error}) after"
                        f" {self.log}, with {self.grabs()}"
                    )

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
        # A file replaced already goes too, whose delete could not be done yet.
        of = f"Film {tmdb - 10} (2020)" if kind == "movie" else f"Season {season}"
        self.may_go |= {i for i, (p, _t) in self.on_disk().items() if of in p.parts}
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
        had = self.in_library(before)
        # A half comes only where there is no whole, and only a runtime or a library file that is
        # itself a half's lets it, or the name of an episode's: "Part 1" may be its title.
        new = set()
        for path, t in after.values():
            slot = (path.parent.name if t["holds"].startswith("film") else "", t["holds"])
            if _downloaded(path) or t["whole"] or slot in had[False]:
                continue
            fits = t["holds"].split(" ")[0] in self.low or (
                not slot[0]
                # Where a runtime is stored, as long as an episode without its adverts may be.
                and (t["length"] or 0) >= select.WHOLE * 60 * (self.runtimes[t["holds"]] or 0)
                and any(mark in t["name"] for mark in TITLED)
            )
            if not (self.untold(t) if slot in had[True] else fits):
                new.add(slot)
        if wrong := [t for t in library if t["holds"] == "something else"] or new:
            raise _Lost(f"{wrong} in the library after {self.log}")
        there = [t for p, t in after.values() if self.root in p.parents and not _downloaded(p)]
        for uid, (path, truth) in before.items():
            if uid in after or uid in self.may_go or truth["bad"] or truth["worthless"]:
                continue
            if not (truth["cut"] and _downloaded(path)) and any(
                t["holds"] == truth["holds"]
                # A whole goes only for a whole as good, and a half for any whole.
                and (
                    (t["whole"], t["quality"]) >= (truth["whole"], truth["quality"])
                    or (truth["length"] is None and self.untold(t))
                )
                for t in there
            ):
                continue
            if self.made_way(uid, truth, after):
                continue
            raise _Lost(
                f"{path} ({truth}) is gone after {self.log}, with {self.grabs()} and {library}"
            )


#: The seeds each run tries; more, by hand, with NOTHING_LOST_SEEDS.
SEEDS = int(os.environ.get("NOTHING_LOST_SEEDS", "60"))


def test_the_whole_of_what_was_asked_for_is_imported_or_kept_in_sight_and_never_a_part_of_it(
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
            world.finish()
            world.arrive()
        except _Lost as lost:
            pytest.fail(f"seed {seed}: {lost}")
        finally:
            fresh.close()
        shutil.rmtree(folder)
