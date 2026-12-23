"""A show on at 00:35, whose releases are named by the night, which one source numbers by the season
and dates a day late and the other numbers by the year: each night it is wanted, asked for by its
date, taken and filed as its own episode, and nobody is asked anything."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.clients.base import DownloadJob, JobStatus
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Importer
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.indexers.search import IndexerSlot
from mediaman.domain.engine.indexers.status import IndexerStatusService, InMemoryStatusStore
from mediaman.domain.engine.library import store
from mediaman.domain.engine.metadata.refresh import RefreshSources, refresh_title
from mediaman.domain.engine.metadata.tvmaze import TvmazeShow
from mediaman.domain.engine.metadata.types import EpisodeInfo, SeasonInfo, SeriesInfo
from mediaman.domain.engine.search.runner import SearchRunner

DAY = timedelta(days=1)
#: Six weeks of weeknights over new year, with the source's seasons parting in the middle of January.
NIGHTS = [
    night
    for n in range(42)
    if (night := date(2025, 12, 15) + n * DAY).weekday() < 5
    and not date(2025, 12, 24) <= night <= date(2026, 1, 4)
]
NEW_SEASON = date(2026, 1, 12)


def _name(night: date) -> str:
    return f"Made.Up.Tonight.{night:%Y.%m.%d}.Some.Guest.1080p.WEB.h264-GRP"


class _Tmdb:
    """Numbered by the season, and dated the day after the night."""

    def series(self, _tmdb_id):
        seasons = {11: [], 12: []}
        for n, night in enumerate(NIGHTS, 1):
            held = seasons[12 if night >= NEW_SEASON else 11]
            held.append(
                EpisodeInfo(
                    12 if night >= NEW_SEASON else 11, len(held) + 1, tmdb_episode_id=n,
                    air_date_utc=str(night + DAY),
                )
            )  # fmt: skip
        return SeriesInfo(
            1, "Made Up Tonight", tvdb_id=4242, year=2014, runtime_minutes=60, by_date=True,
            seasons=tuple(SeasonInfo(n, tuple(eps)) for n, eps in seasons.items()),
        )  # fmt: skip

    def named(self, _name):
        return ()


class _Tvmaze:
    """Numbered by the year, and dated by the night."""

    def lookup(self, **_ids):
        return TvmazeShow(tvmaze_id=77, title="Made Up Tonight")

    def episodes(self, _tvmaze_id):
        years: dict[int, list[EpisodeInfo]] = {}
        for night in NIGHTS:
            held = years.setdefault(night.year, [])
            held.append(
                EpisodeInfo(
                    night.year, len(held) + 1, aired_on=str(night), after_midnight=True,
                    air_date_utc=f"{night + DAY}T05:35:00+00:00", runtime_minutes=60,
                )
            )  # fmt: skip
        return tuple(SeasonInfo(year, tuple(eps)) for year, eps in years.items())


class _Indexer:
    """Has each night's post some hours after it, and gives those of a year or a day alone."""

    def __init__(self, world: _World) -> None:
        self.world, self.asked = world, []

    def search(self, _kind, *, season=None, episode=None, **_):
        self.asked.append((season, episode))
        asked = f"{season}/{episode}" if episode else f"{season}/"
        return [
            NewznabItem(
                title=_name(night), guid=f"guid-{night}", link="https://dl.example.invalid/get",
                size=2 * 1024**3, pubdate=self.world.posted(night), indexer_id=self.world.indexer,
                categories=(5040,), grabs=None, tvdbid=4242, imdbid=None, tmdbid=None,
                tvmazeid=None,
            )
            for night in NIGHTS
            if self.world.posted(night) <= self.world.now and f"{night:%Y/%m/%d}".startswith(asked)
        ]  # fmt: skip


class _World:
    def __init__(self, conn, tmp_path) -> None:
        self.conn, self.now = conn, datetime(2026, 1, 13, 12, 0, tzinfo=UTC)
        self.root = tmp_path / "tv"
        self.job = self.root / ".mediaman-incoming" / "mm-tv" / "job"
        self.job.mkdir(parents=True)
        (self.root / "Quiet Orchard").mkdir()
        profile = conn.execute(
            "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
            " max_quality) VALUES ('Example HD', 'tv', 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p')"
        ).lastrowid
        self.indexer = conn.execute(
            "INSERT INTO engine_indexers (name, base_url, api_key, added_at)"
            " VALUES ('one', 'https://one.example.invalid', 'x', ?)",
            (self.stamp,),
        ).lastrowid
        conn.commit()
        root_id = store.add_root_folder(conn, "tv", str(self.root), self.stamp)
        # Only what airs from now on is wanted.
        self.show = store.add_series(
            conn, tmdb_id=1, title="Made Up Tonight", now=self.stamp, monitor_new="future",
            profile_id=profile, root_folder_id=root_id, path="Made Up Tonight",
        )  # fmt: skip
        self.sources = RefreshSources(tmdb=_Tmdb(), tvmaze=_Tvmaze())
        self.site = _Indexer(self)
        self.grabs: list[str] = []
        status = IndexerStatusService(InMemoryStatusStore(), clock=lambda: self.now)
        slots = [IndexerSlot(id=self.indexer, name="One", client=self.site)]
        self.runner = SearchRunner(slots, status, self, clock=lambda: self.now)
        self.runner.start()

    @property
    def stamp(self) -> str:
        return self.now.isoformat()

    def posted(self, night: date) -> datetime:
        return datetime(night.year, night.month, night.day, 9, tzinfo=UTC) + DAY

    def refresh(self) -> None:
        assert refresh_title(self.conn, "series", self.show, self.now, self.sources) is not None

    def grab(self, verdict, ctx, **_) -> str:
        found = verdict.candidate
        self.grabs.append(found.name)
        grab = state.begin_grab(
            self.conn, tracking_id=f"trk-{found.guid}", kind="tv", title_id=self.show,
            release_title=found.name, origin="backlog", now=self.stamp, guid=found.guid,
            episode_ids=list(found.episode_ids),
        )  # fmt: skip
        state.set_grab_state(self.conn, grab, "completed", self.stamp)
        return f"trk-{found.guid}"

    def land(self, name: str) -> None:
        """The import of the finished download of the release *name*."""
        (self.job / f"{name.lower()}.mkv").write_bytes(b"a video " * 9)
        tracking = self.conn.execute(
            "SELECT tracking_id FROM engine_grabs WHERE release_title = ?", (name,)
        ).fetchone()[0]
        Importer(lambda: self.conn, clock=lambda: self.stamp, read=lambda _p: 3600.0).import_job(
            DownloadJob(
                client_id="1", tracking_id=tracking, name="job", status=JobStatus.COMPLETED,
                category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
            ),
            str(self.job),
        )  # fmt: skip
        self.job.mkdir(exist_ok=True)

    def reviewed(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM engine_episodes WHERE numbering_review = 1"
        ).fetchone()[0]

    def missing(self) -> set[int]:
        lists = planner.wanted_lists(self.conn, self.now)
        return {slot for unit in lists.missing for slot in unit.slots}

    def filed(self) -> dict[int, str]:
        """The TMDB id of each episode with a file, and what the file came from."""
        return {
            row["tmdb_episode_id"]: store.get_episode_file(self.conn, row["file_id"])[
                "release_title"
            ]
            for row in store.list_episodes(self.conn, self.show)
            if row["file_id"] is not None
        }


@pytest.fixture
def world(conn, monkeypatch, tmp_path):
    # Searches wait until a download client is set up.
    conn.execute(
        "INSERT INTO engine_download_clients (kind, name, url)"
        " VALUES ('stand-in', 'client', 'http://client.example.invalid')"
    )
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    w = _World(conn, tmp_path)
    yield w
    w.runner.stop()


def test_each_night_is_wanted_asked_for_by_its_date_taken_and_filed_as_its_own(world):
    world.refresh()
    assert world.reviewed() == 0
    assert world.missing() == set()

    filed = {}
    for night in (date(2026, 1, 13), date(2026, 1, 14), date(2026, 1, 15)):
        world.now = world.posted(night) + timedelta(hours=1)
        world.refresh()
        assert world.reviewed() == 0
        [row] = [
            r for r in store.list_episodes(world.conn, world.show) if r["aired_on"] == str(night)
        ]
        assert world.missing() == {row["id"]}

        world.site.asked.clear()
        search_state.enqueue(world.conn, Unit("tv", world.show, 12), "new_episode", world.stamp)
        world.runner.run_next()
        assert (2026, f"{night:%m/%d}") in world.site.asked
        assert world.grabs[-1] == _name(night)

        world.land(_name(night))
        filed[NIGHTS.index(night) + 1] = _name(night)
        assert world.filed() == filed
        assert world.missing() == set()
    [last] = [r for r in store.list_episodes(world.conn, world.show) if r["file_id"]][-1:]
    assert (last["season_number"], last["episode_number"]) == (12, 4)
    [files] = [list(Path(world.root, "Made Up Tonight").rglob("*S12E04*.mkv"))]
    assert len(files) == 1
    assert len(world.grabs) == 3
