"""Which pictures a hero treats as failed: those that did not load, and wide art that is not wide."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from mediaman.platform.storage import disk_cache
from mediaman.web.routes.watch import image_api

HARNESS = Path(__file__).parent / "js" / "broken_poster_harness.js"
_STATIC = Path(image_api.__file__).parents[2] / "static"


def _run() -> dict:
    result = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_art_too_square_or_too_small_for_a_wide_hero_counts_as_failed() -> None:
    assert _run()["marks"] == {
        "wide": False,
        "portrait": True,
        "square": True,
        "tiny": True,
        "poster": False,
        "srcset": False,
        "srcsetTiny": True,
        "srcsetHalf": False,
        "failed": True,
        "earlyPortrait": True,
        "earlyWide": False,
        "pending": False,
    }


def test_only_a_picture_that_fits_is_marked_as_one_and_at_once_when_it_had_loaded_before() -> None:
    assert _run()["fits"] == {
        "loads": "",
        "thenTall": None,
        "thenWide": "",
        "thenGone": None,
        "early": "at-once",
        "earlyThenItsEvent": "at-once",
        "earlyTall": None,
        "pending": None,
        "poster": None,
    }


def test_a_picture_with_another_to_try_is_marked_only_when_that_one_fails_too() -> None:
    out = _run()["retries"]
    trying = {"src": "/next.jpg", "marked": False, "retrying": True}
    shown = {"src": "/next.jpg", "marked": False, "retrying": False}
    given_up = {"src": "/next.jpg", "marked": True, "retrying": False}

    for name in ("unfitThenWide", "goneThenWide", "early", "earlyGone"):
        assert out[name] == [trying, shown], name
    for name in ("unfitTwice", "unfitThenGone"):
        assert out[name] == [trying, given_up], name
    assert out["wide"][0] == {"src": None, "marked": False, "retrying": False}


def test_a_banner_s_blurred_copy_goes_on_to_the_next_picture_with_it() -> None:
    out = _run()["copies"]
    # a first picture too narrow still loads, so the copy would keep showing it
    assert out["unfit"] == out["gone"] == {"src": "/next.jpg", "next": None}
    assert out["wide"] == {"src": "/x.jpg", "next": "/next.jpg"}


def test_a_failed_picture_is_marked_at_once_and_tried_three_times_behind_its_stand_in() -> None:
    out = _run()["tries"]
    assert out["comesBack"]["seen"][:2] == [[True, 0, 0], [True, 1, 0]]
    assert out["comesBack"]["seen"][-1] == [False, 1, 1]
    assert out["second"]["seen"][3] == [True, 2, 0]
    assert out["second"]["seen"][-1] == [False, 2, 1]
    assert out["early"]["seen"] == [[True, 1, 0], ["coming", 1, 1]]
    assert out["never"]["seen"][-1] == [True, 3, 0]
    assert all(marked for marked, *_ in out["never"]["seen"])
    # What the try found may fail on the page all the same; that does not go on for ever.
    assert out["failsAgain"]["seen"][-1] == [True, 3, 3]
    # One that loaded and failed later has its tries back.
    assert out["laterAgain"]["seen"][-1] == [True, 3, 1]


def test_an_episode_still_that_failed_is_tried_again_like_a_picture() -> None:
    out = _run()["tries"]["still"]["seen"]
    assert out[0] == [True, 0, 0] and out[-1] == [False, 1, 1]


def test_a_picture_that_failed_before_it_was_on_the_page_is_marked_and_tried_again() -> None:
    out = _run()["tries"]
    # Its error event went nowhere: it is found failed as it arrives.
    assert out["failedAway"]["seen"][0] == [True, 0, 0]
    assert out["failedAway"]["seen"][-1] == [False, 1, 1]
    # One already marked is not given a second set of tries by arriving.
    assert out["arrivesMarked"]["seen"][-1] == [True, 1, 0]


def test_a_marked_picture_given_another_address_that_loads_is_shown() -> None:
    out = _run()["tries"]
    assert [mark for mark, *_ in out["swapped"]["seen"]] == [True, True, "coming", False]
    # Wide art is still judged by its shape first.
    assert out["swappedWide"]["seen"][-1][0] is True


def test_a_picture_that_comes_back_fades_in_unless_motion_is_reduced() -> None:
    out = _run()["tries"]
    assert out["comesBack"]["fades"] == out["second"]["fades"] == 1
    assert out["calm"]["fades"] == 0
    assert out["plain"]["fades"] == 0


def test_a_stand_in_stays_until_the_picture_is_wholly_over_it() -> None:
    out = {name: [mark for mark, *_ in got["seen"]] for name, got in _run()["tries"].items()}
    assert out["comesBack"] == [True, True, "coming", "coming", False]
    # With no fade, it goes once the picture has been drawn whole.
    assert out["calm"] == [True, True, "coming", "coming", False]
    assert out["failsAgain"][3] is True


def test_a_card_s_box_shows_its_no_art_stand_in_from_the_failure_until_the_picture_is_over_it() -> (
    None
):
    out = _run()["tries"]
    assert out["tintedBack"]["box"] == [True, True, True, True, False]
    # A box that draws no stand-in of its own is left alone.
    assert not any(out["comesBack"]["box"])


def test_only_a_picture_still_wanted_at_that_address_is_tried_again() -> None:
    out = {name: got["seen"][-1] for name, got in _run()["tries"].items()}
    assert out["otherWaiting"] == [False, 0, 0]
    assert out["otherAsking"] == out["afreshAsking"] == [False, 1, 0]
    assert out["gone"] == out["hidden"] == [True, 0, 0]
    assert out["goneAsking"] == out["hiddenAsking"] == [True, 1, 0]
    assert out["elsewhere"] == out["unfit"] == [True, 0, 0]
    assert out["next"] == [True, 0, 1]


def test_the_last_try_comes_after_the_route_stops_refusing_and_the_first_comes_soon() -> None:
    waits = _run()["tries"]["never"]["waits"]
    first, last = waits[0], max(waits)
    assert first <= 5000
    # One comes while a person still waits on the page.
    assert sorted(waits)[1] <= 30000
    assert last > 1000 * max(image_api._IMG_LIMITER._window, disk_cache.BACKOFF_S)
    assert waits.index(last) > 0


def test_pictures_that_failed_together_are_asked_for_a_few_at_a_time() -> None:
    for name, got in _run()["crowds"].items():
        assert got["total"] == 300, name
        assert got["most"] <= 4, name
        assert got["inSecond"] <= 8, name


def test_pictures_in_view_are_asked_for_before_those_further_on() -> None:
    first = _run()["seenFirst"]
    # The first few go before the rest have come to their turn; at the next free slot, those in view.
    assert first == [0, 1, 2, 3, 37, 39, 4]


def test_a_picture_that_fails_again_while_it_waits_has_no_second_set_of_tries() -> None:
    out = _run()["tries"]
    assert out["sameAgain"]["seen"][-1] == out["sameAgainAsking"]["seen"][-1] == [True, 3, 0]


def test_a_picture_with_a_srcset_goes_on_to_the_next_picture_and_is_asked_again_by_its_address() -> (
    None
):
    out = _run()
    assert out["tries"]["nextOverSrcset"]["drawn"] == "/api/poster/7"
    assert out["copies"]["srcset"] == "/next.jpg"
    assert out["tries"]["retryOverSrcset"]["drawn"] == "/api/watch/img/tmdb/w342/a.jpg"


def test_the_srcset_is_given_the_new_address_so_the_old_one_is_never_drawn_from_src_alone() -> None:
    tries = _run()["tries"]
    assert tries["nextOverSrcset"]["bare"] == []
    assert tries["retryOverSrcset"]["bare"] == []


def test_a_box_around_a_picture_element_shows_its_stand_in_too() -> None:
    assert _run()["inPicture"] is True


@pytest.mark.parametrize(
    ("sheet", "img"),
    [("_watch_search.css", ".watch-mini img"), ("_watch_browse.css", ".rec-spot__thumb img")],
)
def test_a_rule_that_lays_out_a_poster_does_not_show_it_once_it_failed(
    sheet: str, img: str
) -> None:
    css = (_STATIC / "css" / sheet).read_text()
    # The rule that lays it out weighs as much as the one that hides a broken picture, and is later.
    after = css[css.index(img + " {") :]
    assert re.search(re.escape(img) + r'\[data-broken=""\] \{ display: none; \}', after)


@pytest.mark.parametrize(
    ("script", "drawn"),
    [
        ("watch/languages.js", "art.setAttribute('data-broken-on-error'"),
        ("watch/languages.js", "fill.setAttribute('data-broken-on-error'"),
        ("profile-taste-checkin.js", 'alt="" decoding="async" data-broken-on-error>'),
    ],
)
def test_a_poster_drawn_outside_the_cards_can_be_marked_as_failed(script: str, drawn: str) -> None:
    assert drawn in (_STATIC / "js" / script).read_text()
