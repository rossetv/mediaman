"""Typing a TV's search from the phone: tv-remote.js under node, on its own template."""

from __future__ import annotations

from tests.unit.web.test_tv_remote_js import _run


def test_a_tv_that_asks_gets_a_box_on_the_phone_whose_words_go_once_typing_rests() -> None:
    out = _run("typeAsked")
    assert out["before"] == {"box": False, "reads": 1}
    # While a TV shows the app the page asks often, so that an ask shows within two seconds.
    assert 18 <= out["readsIdle"] - 1 <= 20
    assert out["box"] == {
        "shown": True,
        "title": "Search on Living room",
        "who": "Ana is watching on Living room",
    }
    assert out["whileTyping"] == 0
    assert out["sent"] == [["/api/tvs/7/search", {"text": "dun"}]]
    assert out["after"] is False and out["toasts"] == []


def test_a_box_opens_on_the_words_typed_for_the_ask_so_far() -> None:
    assert _run("typeSeeded") == {"value": "the bl", "posts": 0}


def test_words_typed_on_the_tv_show_in_the_box_and_the_phone_s_own_stay_once_sent() -> None:
    out = _run("typeFromTv")
    assert out["fromTv"] == "dune"
    assert (out["mine"], out["posts"]) == ("dune p", ["dune p"])


def test_words_sent_after_the_ask_ran_out_close_the_box_and_say_so() -> None:
    out = _run("typeLate")
    assert out["shown"] is False
    assert out["toasts"] == ["Living room is no longer asking for a search."]


def test_with_no_tv_in_the_app_and_nothing_playing_the_page_still_asks_once() -> None:
    assert _run("typeIdle") == {"box": False, "reads": 1}


def test_a_title_started_from_the_tv_by_someone_else_says_who_started_it_there() -> None:
    assert _run("startedOnTv").startswith("Started on the TV by Ana.")


def test_a_tv_in_the_app_is_watched_for_only_while_the_page_is_seen() -> None:
    out = _run("typeHidden")
    assert out["whileHidden"] == 0
    assert out["after"] >= 3
