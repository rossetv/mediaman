"""How far an NZBGet download has come, as the queue reads it."""

from __future__ import annotations

import pytest

from mediaman.services.downloads.download_queue.queue import parse_nzb_queue


@pytest.mark.parametrize(("size", "left", "pct"), [(1000, 4, 99), (1000, 0, 100), (1000, 500, 50)])
def test_only_an_nzbget_download_with_nothing_left_is_at_100(size, left, pct) -> None:
    nzb = {"NZBName": "Some.Film.2024.1080p", "FileSizeMB": size, "RemainingSizeMB": left}
    (parsed,) = parse_nzb_queue([nzb])
    assert parsed["progress"] == pct
