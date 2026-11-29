"""The TV app's title and person screens (static/js/tv/title.js, person.js), run beside the real
tv.js under node against a fake server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node
from tests.unit.web._css import px, rgb, rules, style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, arg: str | None = None):
    args = ("app", scenario) + ((arg,) if arg is not None else ())
    result = run_node(HARNESS, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_film_resumes_by_ok_and_starts_over_from_nought_with_its_title_as_text() -> None:
    out = _run("titleFilm")
    assert out["name"] == "Glass <b>Orchard</b>" and out["markup"] == 0
    assert out["buttons"][0].startswith("Resume") and "42 min left" in out["buttons"][0]
    assert out["focused"].startswith("Resume")
    assert out["plays"] == [
        {"rating_key": "101", "position_s": None, "confirm": False},
        {"rating_key": "101", "position_s": 0, "confirm": False},
    ]


def test_a_busy_tv_asks_before_stopping_what_plays_and_plays_only_when_told() -> None:
    told = _run("titleBusy", "Play this")
    assert "Dune" in told["asked"] and "bob" in told["asked"]
    assert [p["confirm"] for p in told["plays"]] == [False, True]
    kept = _run("titleBusy", "Cancel")
    assert [p["confirm"] for p in kept["plays"]] == [False]
    assert kept["dialog"] is None


@pytest.mark.parametrize(
    ("how", "words"),
    [
        ("429:too_many_streams", "as many screens"),
        ("409:superseded", "same moment"),
        # The TV has its own Audio & subtitles menu: the phone is not where to go.
        ("409:track_unavailable", "in Audio & subtitles"),
        ("502:unreachable", "Plex is not answering"),
    ],
)
def test_a_play_that_fails_says_why_and_is_never_tried_again_alone(how: str, words: str) -> None:
    out = _run("titlePlayFails", how)
    assert words in out["said"]
    assert out["plays"] == 1


def test_a_show_marks_next_up_switches_season_on_focus_rest_and_plays_episodes() -> None:
    out = _run("titleShow")
    assert out["buttons"][0] == "Play S1 E2"
    assert (out["tabs"], out["on"], out["next"]) == (
        ["Season 1", "Season 2"],
        "Season 1",
        "Episode 2",
    )
    # Passing over a season asks for nothing; resting on it does.
    assert out["early"] == 0
    assert out["later"] == {"asked": 1, "eps": ["Episode 1", "Episode 2"], "on": "Season 2"}
    # One in progress resumes; one not begun starts at its start.
    assert out["plays"] == [
        {"rating_key": "f1", "position_s": None, "confirm": False},
        {"rating_key": "f2", "position_s": 0, "confirm": False},
    ]


@pytest.mark.parametrize(
    ("status", "said", "after"),
    [
        ("200", "Radarr took it.", ["Asked for"]),
        ("none", "already on its way", ["Already asked for"]),
        ("leaving", "Keep it first", ["Request"]),
        ("off", "Downloads are off for this show", ["Request"]),
        ("409", "asked for already", ["Already asked for"]),
        ("repeat", "asked for already", ["Already asked for"]),
        ("downloading", "downloading already", ["Already downloading"]),
        ("429", "Too many download requests", ["Request"]),
        ("502", "Not asked for: Radarr said no", ["Request"]),
        ("0", "not answering", ["Request"]),
    ],
)
def test_a_film_request_is_confirmed_sent_and_its_outcome_told(
    status: str, said: str, after: list[str]
) -> None:
    out = _run("titleRequest", status)
    assert out["before"] == ["Request"] and "Request Glass" in out["asked"]
    # A recommendation's own address is not the TV's: the TV asks by the TMDB id.
    assert out["bodies"] == [
        {"media_type": "movie", "tmdb_id": 77, "title": "Glass <b>Orchard</b>"}
    ]
    assert said in out["said"]
    assert out["after"] == after
    # What stands where the Request button was keeps the focus.
    assert out["focused"] == after[0]


def test_a_title_already_downloading_offers_no_request() -> None:
    assert _run("titleDownloading") == ["Downloading · 40%"]


def test_a_show_asks_only_for_the_seasons_left_ticked() -> None:
    out = _run("titleSeasons")
    assert out["chips"] == ["Season 3", "Season 4"]
    assert (out["ask"], out["one"]) == ("Ask for 2 seasons", "Ask for 1 season")
    assert out["bodies"] == [
        {"media_type": "tv", "tmdb_id": 55, "title": "Severed", "search_seasons": [4]}
    ]
    assert out["after"] == ["Play S1 E2", "Asked for"]


def test_a_focused_season_tab_is_always_whole_on_the_screen() -> None:
    edge = 1728  # a row's width inside the screen's margins
    for left, right in _run("titleTabs").values():
        assert left >= 0 and right <= edge


def test_choose_a_season_is_dimmed_and_asks_for_nothing_while_none_is_ticked() -> None:
    out = _run("titleSeasonsNone")
    assert (out["label"], out["off"], out["disabled"]) == ("Choose a season", True, "true")
    assert (out["sent"], out["open"]) == (0, True)
    assert out["after"] == {"label": "Ask for 1 season", "off": False}
    assert float(style(".tvx .tvx-btn.is-off", "tv-title.css")["opacity"]) < 1


def test_a_season_chip_keeps_its_width_when_unticked() -> None:
    unticked = style(".tvx .tvt-chip:before", "tv-title.css")
    ticked = style(".tvx .tvt-chip.is-on:before", "tv-title.css")
    assert unticked["content"] == ticked.get("content", unticked["content"])
    assert "display" not in ticked and unticked.get("visibility") == "hidden"


def test_keeps_four_buttons_fit_on_one_line_of_a_dialog() -> None:
    box, button = style(".tvx-dlg", "tv-app.css"), style(".tvx-btn", "tv-app.css")
    assert button["white-space"] == "nowrap"
    inner = px(box["width"]) - 2 * px(box["padding"].split()[1])
    pad, margin = (
        px(button["padding"].split()[1]),
        px(style(".tvx .tvx-btn", "tv-app.css")["margin"].split()[1]),
    )
    # Bold Helvetica runs to about .6 of its size a letter.
    letter = 0.6 * px(button["font-size"])
    labels = ["7 days", "30 days", "90 days", "Cancel"]
    assert sum(len(w) * letter + 2 * (pad + margin) for w in labels) <= inner


def test_a_toast_never_covers_the_top_bar() -> None:
    toast, bar = style(".tvx-toast", "tv-app.css"), style(".tva-bar", "tv-app.css")
    assert "top" not in toast or px(toast["top"]) >= px(bar["top"]) + px(bar["height"])


def test_a_toast_is_opaque_and_edged_so_nothing_behind_reads_through() -> None:
    backgrounds = [
        decls["background"]
        for _, selectors, decls in rules("tv-app.css")
        if ".tvx-toast" in selectors and "background" in decls
    ]
    # Under every browser, a token's colour included: none lets the page through.
    assert backgrounds and all(len(rgb(b)) == 3 for b in backgrounds)
    toast = style(".tvx-toast", "tv-app.css")
    assert toast["box-shadow"].startswith("0 0 0 2px #000")


def test_a_leaving_film_is_kept_for_the_days_chosen_and_the_keep_can_be_undone() -> None:
    out = _run("titleKeep")
    assert out["note"] == "Leaving in 3 days"
    assert out["keep"] == [{"media_item_id": "m101", "days": 30}]
    assert "Undo keep" in out["kept"]["buttons"] and "Keep" not in out["kept"]["buttons"]
    assert out["kept"]["note"] == "Kept for 30 days"
    assert out["unkeep"] == [{"media_item_id": "m101"}]
    assert out["after"][-1] == "Keep"


def test_a_face_opens_the_person_whose_library_titles_come_first_and_open_as_held() -> None:
    out = _run("titleCast")
    # A credit with no person behind it is no face.
    assert out["faces"] == ["Ana Lund"]
    assert out["person"]["top"] == "person"
    assert out["person"]["heads"] == ["In your library", "Not in your library"]
    assert out["person"]["cards"] == ["Near", "Far"] and out["person"]["focused"].startswith("Near")
    assert out["top"] == "title"
    assert out["asked"] == ["app/title/movie-101", "app/person/7", "app/title/movie-8"]


def test_a_title_that_cannot_be_read_says_so_and_tries_again_on_ok() -> None:
    out = _run("titleFails")
    assert "not here any more" in out["said"] and out["focused"] == "Try again"
    assert out["after"]["asked"] == 2 and out["after"]["buttons"][1] == "Start over"


def test_a_show_still_downloading_with_nothing_to_play_opens_on_its_state_not_on_the_cast() -> None:
    assert _run("titleComing") == {"focused": "tvt-state", "text": "Downloading"}


def test_a_show_whose_seasons_are_only_asked_for_opens_on_its_state_not_on_the_cast() -> None:
    assert _run("titleComing", "asked") == {"focused": "tvt-state", "text": "Asked for"}


def test_a_row_heading_leaves_room_for_the_ring_of_the_card_under_it_as_home_does() -> None:
    (margin,) = [d["margin"] for w, s, d in rules("tv-title.css") if not w and ".tvt-h" in s]
    assert px(margin.split()[2]) >= 28
