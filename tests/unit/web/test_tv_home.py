"""The TV app's Home (static/js/tv/home.js, rows.js) run beside the real tv.js, under node, against a fake server."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/tv-rows.css"


def _run(scenario: str):
    result = run_node(HARNESS, "home", scenario, node_args=("--expose-internals",), timeout=60)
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


def test_the_hero_changes_only_once_the_focus_rests_and_cross_fades_to_one_picture() -> None:
    out = _run("hero")
    assert (out["soon"], out["passing"]) == ("Title c1", "Title c1")
    assert (out["rested"], out["kick"], out["layers"]) == ("Title d1", "Downloading", 1)


def test_play_on_a_library_card_asks_before_stopping_someone_elses_film_and_ok_opens_a_title() -> None:
    out = _run("press")
    assert out["dialog"].startswith("Dune is playing for bob.")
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


def test_home_dims_after_ten_idle_minutes_drifts_each_minute_and_the_first_key_only_wakes_it() -> None:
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
