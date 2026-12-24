"""The migration holds one title's arr data at a time, not the whole library's."""

from __future__ import annotations

import tracemalloc

import pytest

from mediaman.domain.engine.migrate import service
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.platform.db import init_db

_EPISODES = 20
_FILES = 10
_PADDING = "x" * 1500  # an overview or media info the migration never reads


class FakeArr:
    """A Sonarr of *count* series that builds each answer fresh and keeps none of them."""

    def __init__(self, count: int) -> None:
        self._count = count
        self.conn = None
        #: The reads made while the database had a write open.
        self.reads_in_a_write: list[str] = []

    def _read(self, what: str) -> None:
        if self.conn is not None and self.conn.in_transaction:
            self.reads_in_a_write.append(what)

    def blocklist(self):
        return []

    def quality_profiles(self):
        items = [{"quality": {"id": 1, "name": "Bluray-1080p"}, "allowed": True}]
        return [
            {"id": 1, "name": "Example HD", "cutoff": 1, "upgradeAllowed": True, "items": items}
        ]

    def root_folders(self):
        return [{"path": "/tv"}]

    def series(self):
        return [
            {
                "id": i, "title": f"Example Show {i}", "tmdbId": 1000 + i, "tvdbId": 5000 + i,
                "path": f"/tv/Example Show {i}", "qualityProfileId": 1, "monitored": True,
                "seasons": [{"seasonNumber": 1, "monitored": True}],
                "overview": _PADDING, "images": [{"url": _PADDING}],
            }
            for i in range(1, self._count + 1)
        ]  # fmt: skip

    def episodes(self, series_id):
        self._read(f"episodes {series_id}")
        return [
            {
                "id": series_id * 1000 + n, "seasonNumber": 1, "episodeNumber": n,
                "monitored": True, "episodeFileId": series_id * 1000 + n % _FILES + 1,
                "overview": _PADDING,
            }
            for n in range(1, _EPISODES + 1)
        ]  # fmt: skip

    def episode_files(self, series_id):
        self._read(f"episode files {series_id}")
        return [
            {
                "id": series_id * 1000 + n + 1, "relativePath": f"Season 01/E{n:02d}.mkv",
                "size": 1_000_000, "quality": {"quality": {"name": "Bluray-1080p"}},
                "mediaInfo": {"padding": _PADDING},
            }
            for n in range(_FILES)
        ]  # fmt: skip


@pytest.fixture(autouse=True)
def _no_disks_and_no_waiting(monkeypatch):
    # The apps' folders are not on this machine, and nobody else wants the database.
    monkeypatch.setattr(service, "missing_root_folders", lambda *_: {})
    monkeypatch.setattr(service, "BATCH_PAUSE_SECONDS", 0)


def _peak_bytes(tmp_path, count: int) -> int:
    conn = init_db(str(tmp_path / f"{count}.db"))
    report = MigrationReport()
    arr = FakeArr(count)
    arr.conn = conn
    tracemalloc.start()
    try:
        data = service.read_arrs(arr, None)
        service.run_adopters(conn, data, report)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    adopted = conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0]
    conn.close()
    assert adopted == count * _EPISODES
    assert arr.reads_in_a_write == []
    return peak


def test_peak_memory_does_not_grow_with_the_number_of_series(tmp_path):
    small = _peak_bytes(tmp_path, 50)
    large = _peak_bytes(tmp_path, 500)

    # Holding every series' episodes would add some 30 MB for the ten times more series.
    assert large < small + 2_000_000


class FakeRadarr(FakeArr):
    def root_folders(self):
        return [{"path": "/movies"}]

    def movies(self):
        return [
            {
                "id": i, "title": f"Example Film {i}", "tmdbId": 2000 + i, "monitored": True,
                "path": f"/movies/Example Film {i}", "qualityProfileId": 1, "movieFileId": i + 500,
            }
            for i in range(1, self._count + 1)
        ]  # fmt: skip

    def movie_files(self, file_ids):
        self._read(f"movie files {file_ids[0]}")
        return [
            {
                "id": f, "movieId": f - 500, "relativePath": f"Film {f}.mkv", "size": 1,
                "quality": {"quality": {"name": "Bluray-1080p"}},
            }
            for f in file_ids
        ]  # fmt: skip


def test_no_arr_is_read_while_a_write_is_open(tmp_path):
    conn = init_db(str(tmp_path / "mediaman.db"))
    sonarr, radarr = FakeArr(60), FakeRadarr(130)
    sonarr.conn = radarr.conn = conn
    report = MigrationReport()

    data = service.read_arrs(sonarr, radarr)
    service.run_adopters(conn, data, report)

    assert conn.execute("SELECT COUNT(*) FROM engine_series").fetchone()[0] == 60
    assert conn.execute("SELECT COUNT(*) FROM engine_movie_files").fetchone()[0] == 130
    assert sonarr.reads_in_a_write + radarr.reads_in_a_write == []
    conn.close()
