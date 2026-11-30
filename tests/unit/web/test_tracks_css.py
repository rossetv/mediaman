"""The Audio & subtitles chooser's stylesheet, read as rules since no layout engine runs here."""

from __future__ import annotations

import pytest

from tests.unit.web._css import style


@pytest.mark.parametrize("part", [".player-av-main", ".player-av-sub"])
def test_a_long_track_name_wraps_whole_rather_than_being_cut(part: str) -> None:
    wraps = style(f".player-av-list {part}", "_player.css")
    assert wraps["white-space"] == "normal"
    assert wraps["overflow-wrap"] == "anywhere"
