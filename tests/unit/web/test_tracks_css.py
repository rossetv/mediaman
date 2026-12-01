"""The Audio & subtitles chooser's stylesheet, read as rules since no layout engine runs here."""

from __future__ import annotations

from tests.unit.web._css import style, text


def test_a_long_track_name_wraps_whole_rather_than_being_cut() -> None:
    wraps = style(".player-av-list .player-av-main", "_player.css")
    assert wraps["white-space"] == "normal"
    assert wraps["overflow-wrap"] == "anywhere"


def test_what_a_track_is_keeps_to_one_line_so_its_rows_are_one_height() -> None:
    assert ".player-av-list .player-av-sub" not in text("_player.css")
    line = style(".player-av-sub", "_player.css")
    assert (line["white-space"], line["text-overflow"]) == ("nowrap", "ellipsis")
