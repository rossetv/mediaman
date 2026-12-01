"""player.js draws text subtitles over the original picture, and says why an original is not offered.

Runs the real player in ``player_harness.js``'s fake DOM, as ``test_player_js.py`` does.
"""

from __future__ import annotations

import pytest

from tests.unit.web.watch.test_player_js import EPISODE, _markup, markup, run  # noqa: F401

VTT = "/api/watch/stream/a1/subtitles/71.vtt?from="


@pytest.fixture(scope="module")
def resumed(tmp_path_factory):
    return _markup(tmp_path_factory, {**EPISODE, "start_s": 1268})


def test_a_drawn_subtitle_is_read_window_by_window_ahead_of_where_it_plays(resumed):
    out = run(resumed, "drawn_windows")
    assert out["asked"] is True
    assert out["first"] == [VTT + "1200", VTT + "1500"]
    assert out["track"] == [
        {
            "mode": "showing",
            "label": "English",
            "language": "en",
            "cues": [
                [1210, 7199.5, "<i>At</i> 1200\nsecond line"],
                [1510, 7199.5, "<i>At</i> 1500\nsecond line"],
            ],
        }
    ]
    assert out["near"] == 2, "the next window is already in"
    assert out["into"] == [VTT + "1800"]
    # The title ends at 3000 s: nothing is asked past it.
    assert out["sought"] == [VTT + "2700"]
    assert out["back"] == 4, "a window read once is not read again"
    assert out["cues"] == [1210, 1510, 1810, 2710]


def test_a_busy_server_is_asked_for_the_subtitle_again_when_it_says(markup):  # noqa: F811
    out = run(markup, "drawn_busy")
    assert (out["first"], out["early"]) == (1, 1)
    assert out["later"][1] == VTT + "0"
    assert out["cues"] == 2


def test_a_subtitle_the_server_cannot_read_starts_again_burned_in_and_says_why(resumed):
    out = run(resumed, "drawn_unreadable", saved={"mediaman.watch.quality": None})
    assert out["starts"] == [["original", True], ["original", True]]
    assert out["from"] == 1268
    assert out["asks"] == 1
    assert out["track"] == [["disabled", 0]]
    assert out["notes"] == [
        "These subtitles can’t be shown over the original picture. Turn them off for Original."
    ]


def test_subtitles_turned_off_bring_the_original_back(markup):  # noqa: F811
    out = run(markup, "drawn_off", saved={"mediaman.watch.quality": None})
    assert out["notes"] == [
        "Original isn’t available with these subtitles. Turn them off for Original."
    ]
    assert out["asked"] == ["original"]
    assert out["pill"].startswith("Original")


def test_drawn_subtitles_turned_off_leave_the_picture(markup):  # noqa: F811
    out = run(markup, "drawn_off", saved={"mediaman.watch.quality": None}, plays="drawn")
    assert out["track"] == [["disabled", 0]]


@pytest.mark.parametrize(
    ("why", "said"),
    [
        ("no_details", "Original isn’t available for this file."),
        ("start_failed", "Original didn’t start. Playing a converted copy."),
        ("dolby_vision", "Its Dolby Vision picture can’t play in this browser."),
        ("browser_cannot_play", "This browser can’t play its picture as it is."),
        ("plex_converts", "Plex converts this file, so Original isn’t available."),
        (
            "cannot_level",
            "Its sound can’t be levelled as it is — turn off Reduce loud sounds for Original.",
        ),
        (
            "image_subtitles",
            "Original isn’t available with these subtitles. Turn them off for Original.",
        ),
    ],
)
def test_the_quality_menu_says_why_the_original_is_not_offered(markup, why, said):  # noqa: F811
    assert run(markup, "drawn_why", plays=why) == [said]


def test_drawn_subtitles_rise_above_the_controls_while_they_show(markup):  # noqa: F811
    out = run(markup, "drawn_lift")
    assert out["idle"]["idle"] is True and out["shown"]["idle"] is False
    idle = {line for line, snaps in out["idle"]["lines"]}
    shown = {line for line, snaps in out["shown"]["lines"]}
    # Lines count up from the foot of the video: the further below -1, the higher.
    assert len(idle) == 1 and len(shown) == 1
    assert min(shown) < min(idle) < -1


def test_the_subtitle_chooser_says_which_subtitles_play_converted(markup):  # noqa: F811
    assert run(markup, "drawn_menu_rows") == [
        ["off", ""],
        ["71", ""],
        ["72", "English · Forced · Plays converted"],
    ]


def test_a_browser_that_draws_no_subtitles_says_none_plays_converted(markup):  # noqa: F811
    rows = run(markup, "drawn_menu_rows", plays="no_cues")
    assert [sub for _, sub in rows] == ["", "", "English · Forced"]


def test_drawn_subtitles_are_left_to_an_iphones_own_full_screen_and_placed_again_after(markup):  # noqa: F811
    out = run(markup, "drawn_own_fullscreen")
    one, two, wrapped = (line for line, _ in out["inline"][:3])
    # Chrome sets a cue's first line where it is told and the rest below: longer ones start higher.
    assert one < -1 and two == wrapped == one - 1
    assert out["full"] == [["auto", 80]] * len(out["full"]) and out["full"]
    assert out["after"] == out["inline"]
    # Kept clear of the picture's sides, as on the TV.
    assert {size for _, size in out["inline"]} == {80}


@pytest.mark.parametrize(
    ("why", "said"),
    [
        (
            "unplayable_dolby_vision_5",
            "Its Dolby Vision picture can’t play in this browser, and Plex can’t convert it.",
        ),
        ("unplayable", "Plex can’t play this file."),
    ],
)
def test_a_file_nothing_can_play_has_no_quality_to_pick(markup, why, said):  # noqa: F811
    out = run(markup, "cannot_play_menu", plays=why)
    assert out["before"] > 0
    assert out["refused"]["ids"] == []
    assert out["refused"]["notes"] == [said]
