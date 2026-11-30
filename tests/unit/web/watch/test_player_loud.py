"""The player's Reduce loud sounds switch: presses while a change is saved, and a server that
cannot level; a start the browser will not play until a press."""

from __future__ import annotations

import pytest

from tests.unit.web.watch.test_player_js import EPISODE, _markup, markup, run  # noqa: F401


def test_presses_while_a_change_is_saved_do_nothing_and_one_change_is_sent(markup):  # noqa: F811
    out = run(markup, "loud_quick")
    assert out["busy"] == {"checked": "true", "busy": "true"}
    assert out["kept"] == [{"reduce_loud": True}]
    assert out["restarts"] == 1
    assert out["after"] == {"checked": "true", "busy": None}
    # Once answered, a press is the person's again.
    assert out["again"] == [{"reduce_loud": True}, {"reduce_loud": False}]


def test_on_a_server_that_cannot_level_the_switch_is_off_and_cannot_be_pressed(markup):  # noqa: F811
    out = run(markup, "loud_unavailable")
    assert (out["checked"], out["disabled"], out["on"]) == ("false", "true", False)
    assert out["sub"] == "Not available on this server"
    assert out["kept"] == 0
    # The switch says it: the stream's own word that it is not levelled is not said again.
    assert out["said"] == []


@pytest.mark.parametrize(
    ("start_s", "said"), [(0, "Press Play to start."), (640, "Press Play to carry on from 10:40.")]
)
def test_a_start_the_browser_refuses_waits_at_its_place_and_asks_for_play(
    tmp_path_factory, start_s, said
):
    page = _markup(tmp_path_factory, {**EPISODE, "start_s": start_s})
    out = run(page, "sound_refused")
    assert out["waiting"] == {"paused": True, "muted": False, "controls": True, "said": [said]}
    assert out["big"] == {"shown": True, "label": "Play"}
    # Newer notes never push it out while the start waits.
    assert out["stays"] == [True]
    # The place it carries on from follows a move, and a note taken away comes back.
    assert out["seeked"] == ["Press Play to carry on from 11:40."]
    assert out["back"] == ["Press Play to carry on from 12:40."]
    # The note and the Play over the picture stay until the press, and go with it.
    assert out["pressed"]["paused"] is False
    assert out["pressed"]["said"] == []
    assert out["pressed"]["big"] is False


def test_a_refused_start_that_then_fails_leaves_only_the_card_that_says_so(markup):  # noqa: F811
    out = run(markup, "refused_then_fails")
    assert out["before"] == ["Press Play to start."]
    assert out["message"] is not None
    assert (out["said"], out["big"]) == ([], False)


def test_a_card_that_clears_itself_over_a_refused_start_gives_back_the_ask_for_play(markup):  # noqa: F811
    out = run(markup, "refused_slow_then_data")
    asks = {"said": ["Press Play to carry on from 1:45."], "big": True}
    assert out["refused"] == {"message": None, **asks}
    # The card stands alone while it shows.
    assert out["slow"] == {"message": "This is taking too long to start.", "said": [], "big": False}
    assert out["loaded"] == {"message": None, **asks}
