"""How far a download has come, as a whole percentage."""

from __future__ import annotations

import pytest

from mediaman.domain.acquisition.fetcher._base import clamp_progress


@pytest.mark.parametrize(
    ("size", "left", "pct"),
    [(1000, 4, 99), (1000, 0, 100), (3, 1, 67), (0, 0, 0), (1000, 1200, 0)],
)
def test_only_a_download_with_nothing_left_is_at_100(size, left, pct) -> None:
    assert clamp_progress(size, left) == pct
