"""The TV app's Home (static/js/tv/home.js, rows.js) run beside the real tv.js, under node, against a fake server."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.helpers.node_batch import run_node
from tests.unit.web._css import style

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/tv-rows.css"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "home", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_home_draws_its_good_rows_leaves_out_a_bad_one_and_focuses_the_first_card() -> None:
    out = _run("drawn")
    assert out["heads"] == ["Continue watching", "Downloading", "Films"]
    assert (out["focused"], out["hero"], out["kick"]) == ("c1", "Title c1", ["Continue watching"])
    assert out["wide"] == [True, True] and out["progress"] == ["40%", "75%"]
    assert out["downloading"] == ["Downloading"]
    # A picture that does not load leaves the title in its place.
    assert out["broken"] == {"img": False, "words": "Title f1"}
    assert out["errors"] == []


def test_a_title_watched_together_says_with_whom_on_its_card_and_in_the_hero() -> None:
    out = _run("together")
    # The face is of the first named, where this TV has it; the words stand alone where not.
    assert out["cards"] == [
        {"text": "With nat", "face": "/a/nat.png", "plain": False},
        {"text": "With Zed +1", "face": None, "plain": True},
    ]
    # How many more is a part of its own, which stays whole where a long name is cut.
    assert out["more"] == [None, "+1"]
    # Said aloud after the title, the name as it is written.
    assert out["labels"] == ["Title c1, with nat", "Title c2, with Zed +1"]
    assert out["hero"] == {"text": "With nat", "face": "/a/nat.png", "plain": False}
    assert out["kick"] == ["Continue watchingWith nat"]
    # No card of another row has one.
    assert out["marks"] == 2
    assert out["broken"] == {"text": "With nat", "face": None, "plain": True}
    assert out["renewed"] == {
        "same": True,
        "mark": {"text": "With Zed", "face": None, "plain": True},
    }
    assert out["errors"] == []


def test_the_mark_of_a_title_watched_together_is_readable_from_the_sofa() -> None:
    mark = style(".tvc-with", "tv-rows.css")
    # No smaller nor lighter than the smallest words the TV app sets anywhere.
    assert (mark["position"], mark["font-size"], mark["font-weight"]) == ("absolute", "24px", "700")
    # Longer names are cut short inside the picture and never widen it; the count after them stays.
    assert mark["overflow"] == "hidden"
    assert style(".tvc-with span", "tv-rows.css")["text-overflow"] == "ellipsis"
    assert style(".tvc-more", "tv-rows.css")["flex"] == "none"
    # In the hero's kicker, which is set in capitals, a name stays as it is written.
    assert style(".tvh-with", "tv-rows.css")["text-transform"] == "none"
    edge = 2 * int(mark["left"][:-2])
    assert int(mark["max-width"][:-2]) + edge == int(style(".tvc-pic", "tv-rows.css")["width"][:-2])
    assert int(style(".tvc-w .tvc-with", "tv-rows.css")["max-width"][:-2]) + edge == 420


def test_the_hero_changes_only_once_the_focus_rests_and_cross_fades_to_one_picture() -> None:
    out = _run("hero")
    assert (out["soon"], out["passing"]) == ("Title c1", "Title c1")
    assert (out["rested"], out["kick"], out["layers"]) == ("Title d1", "Downloading", 1)


def test_play_on_a_library_card_asks_before_stopping_a_film_and_ok_opens_a_title() -> None:
    out = _run("press")
    assert out["dialog"].startswith("Stop what is playing?") and "Dune" in out["dialog"]
    assert out["plays"] == [
        {"rating_key": "2", "confirm": False},
        {"rating_key": "2", "confirm": True},
    ]
    # The film is fetched with a poll at once, not the next one in turn.
    assert out["polledAtOnce"]
    # A card being downloaded has nothing to play; OK still opens it.
    assert out["downloading"] == 2
    assert out["log"] == ["title d1"] and out["errors"] == []


def test_only_cards_near_the_focus_hold_a_picture_and_more_comes_near_the_end() -> None:
    out = _run("live")
    assert out["first"] == list(range(11))
    assert out["moved"] == [2, 22]
    assert (out["before"], out["asked"], out["cards"]) == (0, 1, 35)


def test_a_row_down_leaves_waking_the_row_two_away_until_the_slide_is_over() -> None:
    assert _run("wakeAfterSlide") == {
        "opened": [True, True, True, False, False],
        "pressed": [True, True, True, False, False],
        "slid": [True, True, True, True, False],
    }


def test_a_home_that_failed_offers_to_try_again_and_an_empty_library_says_so() -> None:
    out = _run("states")
    assert "Home didn’t load" in out["failed"]["said"] and out["failed"]["focused"] == "Try again"
    assert out["empty"].startswith("Nothing to watch yet")
    assert out["errors"] == []


def test_back_from_a_lower_row_comes_to_the_first_row_before_asking_to_leave() -> None:
    out = _run("back")
    assert out["low"] == "f1"
    assert (out["back"], out["dialog"], out["top"]) == ("c2", 0, "home")
    assert out["then"] == 1


def test_a_slow_home_tries_once_more_under_its_skeleton_then_says_it_is_taking_too_long() -> None:
    out = _run("slow")
    assert out["retrying"] == {"tries": 2, "sk": 1, "said": 0}
    assert out["failed"]["tries"] == 2 and out["failed"]["focused"] == "Try again"
    assert (
        "taking too long" in out["failed"]["said"]
        and "can’t be reached" not in out["failed"]["said"]
    )
    assert out["drawn"] == ["Continue watching", "Downloading", "Films"]


def test_a_late_row_is_fetched_on_its_own_and_put_in_its_place_with_the_focus_kept() -> None:
    out = _run("late")
    assert out["asked"] == 1
    assert out["heads"] == ["Continue watching", "Watch next", "Films"]
    assert (out["focused"], out["hero"], out["below"]) == ("c1", "Title c1", "n1")
    assert out["alone"] == {"heads": ["Watch next"], "focused": "n1", "sk": 0}


def test_the_bar_is_come_into_on_the_home_tab_never_back() -> None:
    out = _run("bar")
    assert (out["loading"], out["up"], out["dialog"]) == ("Home", "Home", 0)


def test_a_person_picked_while_home_is_slow_waits_on_the_home_tab_then_lands_on_the_first_row() -> (
    None
):
    out = _run("picked")
    assert (out["asked"], out["top"], out["waiting"], out["came"]) == (2, "home", "Home", "c1")
    pressed = _run("picked", "ok")
    assert pressed["dialog"] == 0 and pressed["came"] == "c1"


def test_the_home_tab_on_a_scrolled_home_comes_back_to_the_first_row() -> None:
    out = _run("tab")
    assert out["focused"] == "c1" and out["deep"] == "tvh"


def test_the_hero_shows_the_cards_backdrop_and_its_poster_where_that_fails() -> None:
    out = _run("backdrop")
    assert out["first"] == ["tvh-back /art/f1"]
    assert out["fallback"] == ["tvh-poster /img/f2"]


def test_the_deep_heros_words_never_rise_back_over_the_rows() -> None:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(), flags=re.S)
    assert re.search(r"\.tvh\.is-deep \.tvh-txt\.is-swap \{[^}]*(?<!-)animation: none", css)


def test_home_dims_after_ten_idle_minutes_drifts_each_minute_and_first_key_only_wakes() -> None:
    out = _run("rest")
    assert (out["before"], out["dimmed"], out["drifted"]) == ("", "tv-rest", "tv-rest tv-d1")
    assert out["woke"] == {"look": "", "focused": "c1"}
    assert out["moved"] == "c2"


def test_the_rows_css_keeps_the_tv_floor() -> None:
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(), flags=re.S)
    assert not re.search(r"grid|(?<![\w-])(gap|inset)\s*:|rgba?\([^)]*/|blur\(", css)
    plain = re.sub(r"@supports \(--a: 0\) \{.*?\n\}", "", css, flags=re.S)
    assert "var(" in css and "var(" not in plain
    # Nothing but transform and opacity moves.
    for moved in re.findall(r"transition(?:-property)?:\s*([^;}]*)", css):
        for part in re.split(r",(?![^(]*\))", moved):
            prop = part.split()[0]
            assert prop in {"transform", "-webkit-transform", "opacity", "visibility", "none"}, part


def test_a_card_with_no_art_or_a_broken_picture_stands_in_tinted_by_its_title_as_the_site_does():
    # The site's own cards tint Har Har Gange 1 and Brightwater 2.
    assert _run("noArt") == [
        [True, "1", False],
        [True, "1", True],
        [False, "2", False],
        [True, "1", False],
    ]


def test_a_hero_with_no_art_is_a_wash_in_its_titles_tint_with_a_stand_in_poster() -> None:
    out = _run("heroNoArt")
    assert out["bare"] == {"tint": "3", "blank": ["3", True]}
    assert out["pictured"] == {"tint": None, "blank": None}
    assert out["broken"] == {"tint": "1", "blank": ["1", False]}


def test_a_card_with_no_poster_or_a_broken_one_shows_its_title_once() -> None:
    assert _run("noPicture") == [True, True, False]
    assert style(".tvc-pic.is-none ~ .tvc-cap", "tv-rows.css")["visibility"] == "hidden"


def test_each_tint_of_a_no_art_box_is_its_own_and_none_is_the_plain_card() -> None:
    plain = style(".tvc-pic", "tv-rows.css")["background"]
    shades = [
        style(f'.is-none[data-tint="{n}"]' if n else ".is-none[data-tint]", "tv-app.css")[
            "background-image"
        ]
        for n in range(6)
    ]
    assert len(set(shades)) == 6 and plain not in shades


def test_the_page_tells_mediaman_once_how_long_its_first_poll_and_home_took() -> None:
    out = _run("check")
    assert out["early"] == 0
    (sent,) = out["sent"]
    assert sent["viewport"] == [1920, 1080]
    assert 0 <= sent["poll_ms"] <= sent["home_ms"] < 1000 and sent["errors"] == 0
