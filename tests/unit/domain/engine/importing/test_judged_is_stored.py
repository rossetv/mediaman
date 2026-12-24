"""What a release was judged to be is what its import stores, so that the same release is never
fetched again over the file it became: made-up names, through the grab and the import."""

from __future__ import annotations

import json
import random
import shutil
from dataclasses import replace

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.api import RejectionKind
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.grab.grabber import Grabber
from mediaman.domain.engine.grab.nzb_fetch import HostPacer
from mediaman.domain.engine.importing.run import Importer, Result
from mediaman.domain.engine.indexers.newznab import NewznabIndexerError, NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService
from mediaman.domain.engine.library import store
from mediaman.domain.engine.search.context import load_context
from tests.helpers.status_store import InMemoryStatusStore
from tests.unit.domain.engine.grab.test_grabber import ISO, NOW

NAMES = 80
TITLES = {
    "film": "Example Film",
    "show": "Example Show",
    # With no group in front, only a name read as anime gives its title an end.
    "anime": "Example Letters in Russian",
}
LANGUAGES = ["", "", "German", "German.DL", "FRENCH", "MULTi", "RUS.ENG", "ENG.SUBS", "DUAL.Audio"]
REVISIONS = ["", "", "PROPER", "REPACK", "REAL", "REAL.PROPER", "REAL.REAL.PROPER", "RERIP2"]
QUALITIES = [
    "SDTV", "DVDRip", "480p.WEB-DL", "720p.HDTV", "1080p.WEBRip", "1080p.WEB-DL", "720p.BluRay",
    "1080p.BluRay.REMUX", "2160p.WEB-DL.HDR", "2160p.UHD.BluRay.DV",
]  # fmt: skip


class _Indexer:
    """Has no NZB for *gone*."""

    gone = ""

    def fetch_nzb(self, url: str) -> bytes:
        if self.gone and url.endswith(self.gone):
            raise NewznabIndexerError("gone", 410)
        return b"<nzb>example</nzb>"


class _Client:
    def add_nzb(self, *_args) -> str:
        return "1"


def _name(rng: random.Random, kind: str) -> str:
    title = TITLES[kind]
    said = [rng.choice(LANGUAGES), rng.choice(REVISIONS), rng.choice(QUALITIES)]
    if kind == "anime" and rng.random() < 0.7:
        front = rng.choice(["", "", "[Example-Subs] "])
        episode = rng.choice(["- 05", "- 05v2", "- S01E05"])
        return f"{front}{title} {episode} " + "".join(f"[{s}]" for s in said if s)
    rng.shuffle(said)
    marker = "2014" if kind == "film" else "S01E05"
    titled = rng.choice(["", "", "Japanese.Garden", "In.French"]) if kind != "film" else ""
    parts = [title.replace(" ", "."), marker, titled, *said]
    name = ".".join(p for p in parts if p) + rng.choice(["-GRP", "-ENG", ""])
    return name if rng.random() < 0.7 else name.replace(".", " ")


@pytest.fixture
def world(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    return _World(conn, tmp_path)


class _World:
    def __init__(self, conn, tmp_path) -> None:
        self.conn, self.tmp, self.n = conn, tmp_path, 0
        self.units = {}
        for kind in TITLES:
            movie = kind == "film"
            [profile] = conn.execute(
                "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
                " max_quality, preferred_language)"
                " VALUES (?, ?, 'SDTV', 'Remux-2160p', 'Remux-2160p', 'en') RETURNING id",
                (kind, "movie" if movie else "tv"),
            ).fetchone()
            conn.commit()
            root = store.add_root_folder(
                conn, "movie" if movie else "tv", str(tmp_path / kind), ISO
            )
            fields = {"title": TITLES[kind], "now": ISO, "root_folder_id": root, "path": "x",
                      "profile_id": profile}  # fmt: skip
            if movie:
                self.units[kind] = Unit(
                    "movie", store.add_movie(conn, tmdb_id=1, year=2014, **fields)
                )
            else:
                series = store.add_series(conn, tmdb_id=len(kind), series_type="anime" if kind == "anime"
                                          else "standard", **fields)  # fmt: skip
                self.episode = store.add_episode(
                    conn, series, 1, 5, absolute_number=5, air_date_utc="2020-01-01T00:00:00+00:00"
                )
                self.units[kind] = Unit("tv", series, 1)
            (tmp_path / kind / "another").mkdir(parents=True)
        self.indexer = _Indexer()
        [indexer] = conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('alpha', 'https://alpha.example.invalid', 'x', ?) RETURNING id", (ISO,)
        ).fetchone()  # fmt: skip
        conn.commit()
        self.slots = {indexer: IndexerSlot(id=indexer, name="Alpha", client=self.indexer)}
        self.importer = Importer(lambda: conn, clock=lambda: ISO, read=lambda _p: 6000.0)

    def context(self, kind: str):
        return load_context(self.conn, self.units[kind], NOW)

    def judged(self, kind: str, name: str):
        """The verdict on the release *name*, with its context, as things stand."""
        ctx = self.context(kind)
        item = NewznabItem(
            title=name, guid=f"guid-{name}", link=f"https://dl.example.invalid/{name}",
            size=2 * 1024**3, pubdate=NOW, indexer_id=next(iter(self.slots)), categories=(),
            grabs=None, tvdbid=None, imdbid=None, tmdbid=None, tvmazeid=None,
        )  # fmt: skip
        return evaluate(build_candidate(item, ctx), ctx, blocklisted=False, free_bytes=None), ctx

    def fetch(self, verdict, ctx, kind: str):
        """Grabs the release and imports it; the file's row."""
        self.n += 1
        status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: NOW)
        grabber = Grabber(
            _Client(), self.slots, status, connect=lambda: self.conn, clock=lambda: NOW,
            pacer=HostPacer(clock=lambda: 0.0, sleep=lambda _s: None),
        )  # fmt: skip
        ref = grabber.grab(verdict, ctx, origin="press", replace_existing=True)
        grab = self.conn.execute("SELECT * FROM engine_grabs WHERE tracking_id = ?", (ref,))
        state.set_grab_state(self.conn, grab.fetchone()["id"], "completed", ISO)
        folder = self.tmp / "jobs" / str(self.n)
        folder.mkdir(parents=True)
        (folder / "video.mkv").write_bytes(b"x" * self.n)
        job = DownloadJob(
            client_id="1", tracking_id=ref, name="job", status=JobStatus.COMPLETED,
            category="x", total_bytes=0, remaining_bytes=0, in_history=True,
        )  # fmt: skip
        done = self.importer.import_job(job, str(folder))
        assert done.result is Result.IMPORTED, done
        if kind == "film":
            file = store.get_movie(self.conn, self.units[kind].title_id)["file_id"]
            return store.get_movie_file(self.conn, file)
        [file] = self.conn.execute(
            "SELECT file_id FROM engine_episodes WHERE series_id = ?", (self.units[kind].title_id,)
        ).fetchone()
        return store.get_episode_file(self.conn, file)

    def forget(self) -> None:
        for kind in TITLES:
            shutil.rmtree(self.tmp / kind / "x", ignore_errors=True)
        self.conn.execute("UPDATE engine_movies SET file_id = NULL")
        self.conn.execute("UPDATE engine_episodes SET file_id = NULL")
        self.conn.commit()


def _refused_for_the_file(verdict) -> bool:
    return RejectionKind.EXISTING_FILE in {r.kind for r in verdict.rejections}


@pytest.mark.parametrize("kind", TITLES)
def test_a_file_is_stored_as_its_release_was_judged(world, kind):
    rng, taken = random.Random(kind), 0
    for _ in range(NAMES):
        name = _name(rng, kind)
        verdict, ctx = world.judged(kind, name)
        if not verdict.accepted:
            continue
        taken += 1
        row, release = world.fetch(verdict, ctx, kind), verdict.candidate
        stored = (
            row["quality_name"], row["revision_real"], row["revision_version"],
            json.loads(row["languages"]),
        )  # fmt: skip
        revision = release.revision
        judged = (release.quality.name, revision.real, revision.version, list(release.languages))
        assert stored == judged, name
        assert _refused_for_the_file(world.judged(kind, name)[0]), name
        world.forget()
    assert taken > NAMES / 2


def test_a_release_is_no_upgrade_over_its_own_file_though_that_is_stored_as_worse(world):
    name = f"{TITLES['anime']} - 05 [1080p][WEB-DL]"
    file = world.fetch(*world.judged("anime", name), "anime")
    world.conn.execute(
        "UPDATE engine_episode_files SET languages = '[\"ru\"]' WHERE id = ?", (file["id"],)
    )
    world.conn.commit()

    assert _refused_for_the_file(world.judged("anime", name)[0])
    other = world.judged("anime", name.replace("[1080p]", "[English][1080p]"))[0]
    assert other.accepted


def test_a_post_whose_twin_was_served_is_no_upgrade_over_the_file_that_became(world):
    name = "Example.Show.S01E05.1080p.WEB-DL.ENG.SUBS.RUS-GRP"
    twin = "Example.Show.S01E05.1080p.WEB-DL.ENGSUBS.RUS-GRP"
    verdict, ctx = world.judged("show", name)
    spare = world.judged("show", twin)[0].candidate
    world.indexer.gone = name
    row = world.fetch(
        replace(verdict, candidate=replace(verdict.candidate, fallbacks=(spare,))), ctx, "show"
    )

    assert row["release_title"] == twin
    assert _refused_for_the_file(world.judged("show", name)[0])
