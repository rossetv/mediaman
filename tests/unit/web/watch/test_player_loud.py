"""The player's Reduce loud sounds switch: presses while a change is saved, and a server that
cannot level; a start the browser will not play with sound."""

from __future__ import annotations

from tests.unit.web.watch.test_player_js import markup, run  # noqa: F401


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


def test_a_start_refused_with_sound_plays_muted_and_says_so(markup):  # noqa: F811
    out = run(markup, "sound_refused", plays="sound")
    assert (out["paused"], out["muted"]) == (False, True)
    assert out["said"] == ["Playing without sound. Press Unmute to hear it."]


def test_a_start_refused_even_muted_waits_for_play_with_the_sound_as_it_was(markup):  # noqa: F811
    out = run(markup, "sound_refused", plays="any")
    assert (out["paused"], out["muted"]) == (True, False)
    assert out["said"] == []
