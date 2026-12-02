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


_MARKED = (
    ":is(.player-top, .player-controls) .player-av-btn:has(.player-av-more:not(:empty))::after"
)


def test_where_the_bar_has_no_room_to_name_the_subtitles_the_pill_still_marks_them_on() -> None:
    narrow = "(max-width: 1199.98px)"
    assert style(".player-av-more", "_player.css", narrow)["display"] == "none"
    # Off leaves .player-av-more empty, so the mark shows only while subtitles are on, and is
    # the pill's own, past the words a narrow pill cuts short.
    assert style(_MARKED, "_player.css", narrow)["content"] == '"CC"'


def test_a_phone_on_its_side_has_room_to_name_the_subtitles_in_full() -> None:
    side = "(min-width: 800px) and (max-height: 520px) and (orientation: landscape)"
    assert style(".player-av-more", "_player.css", side)["display"] == "inline"
    assert style(_MARKED, "_player.css", side)["content"] == "none"
