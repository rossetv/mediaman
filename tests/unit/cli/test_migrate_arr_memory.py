"""The migration holds one title's arr data at a time, not the whole library's."""

from __future__ import annotations

import tracemalloc

from mediaman.cli import migrate_arr
from mediaman.domain.engine.migrate.report import MigrationReport
from mediaman.platform.db import init_db

_EPISODES = 20
_FILES = 10
_PADDING = "x" * 1500  # an overview or media info the migration never reads


class FakeArr:
    """A Sonarr of *count* series that builds each answer fresh and keeps none of them."""

    notes: list[str] = []

    def __init__(self, count: int) -> None:
        self._count = count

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
        return [
            {
                "id": series_id * 1000 + n, "seasonNumber": 1, "episodeNumber": n,
                "monitored": True, "episodeFileId": series_id * 1000 + n % _FILES + 1,
                "overview": _PADDING,
            }
            for n in range(1, _EPISODES + 1)
        ]  # fmt: skip

    def episode_files(self, series_id):
        return [
            {
                "id": series_id * 1000 + n + 1, "relativePath": f"Season 01/E{n:02d}.mkv",
                "size": 1_000_000, "quality": {"quality": {"name": "Bluray-1080p"}},
                "mediaInfo": {"padding": _PADDING},
            }
            for n in range(_FILES)
        ]  # fmt: skip


def _peak_bytes(tmp_path, count: int) -> int:
    conn = init_db(str(tmp_path / f"{count}.db"))
    report = MigrationReport()
    tracemalloc.start()
    try:
        data = migrate_arr.read_arrs(FakeArr(count), None, report)
        migrate_arr.run_adopters(conn, data, report)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    adopted = conn.execute("SELECT COUNT(*) FROM engine_episodes").fetchone()[0]
    conn.close()
    assert adopted == count * _EPISODES
    return peak


def test_peak_memory_does_not_grow_with_the_number_of_series(tmp_path):
    small = _peak_bytes(tmp_path, 50)
    large = _peak_bytes(tmp_path, 500)

    # Holding every series' episodes would add some 30 MB for the ten times more series.
    assert large < small + 2_000_000
