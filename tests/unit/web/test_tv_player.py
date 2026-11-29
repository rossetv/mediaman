"""The TV's player over the app: its controls, the Audio & subtitles panel, the remote's keys and
a phone taking the TV over, run through the real tv.js and tv/tracks.js against a fake server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "player", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_controls_offer_tracks_and_the_next_episode_only_where_there_are_some() -> None:
    out = _run("controls")
    assert out["full"] == [
        "10Back 10 seconds",
        "Pause",
        "10Forward 10 seconds",
        "Audio & subtitles",
        "Next episode",
        "Stop",
    ]
    # With nobody chosen on the TV the tracks route would refuse, and a film has no next episode.
    assert out["bare"] == ["10Back 10 seconds", "Pause", "10Forward 10 seconds", "Stop"]


def test_a_track_picked_in_the_panel_is_sent_for_this_play_and_the_panel_goes() -> None:
    out = _run("pick")
    assert out["opened"][0] == "tk-o on f English5.1"
    assert "tk-o on Off" in out["opened"]
    assert out["moved"][1] == "tk-o f FrenchStereo"
    assert out["sent"] == [{"play_id": "p1", "audio": "2"}]
    assert out["gone"] and out["polled"]
    assert out["ov"] == "ov"


def test_subtitles_picked_in_their_column_are_sent_as_subtitles() -> None:
    assert _run("pickSubtitles") == [{"play_id": "p1", "subtitle": "31"}]


def test_a_refused_change_keeps_the_panel_and_says_why() -> None:
    out = _run("refused")
    assert out["open"] and "isn’t there any more" in out["said"]


def test_an_audio_plex_refused_is_said_with_the_old_one_kept_and_the_next_pick_goes_on() -> None:
    out = _run("keptOld")
    assert out["said"] == "That audio can’t be played. Kept the one you had."
    assert out["options"][:2] == ["tk-o on English5.1", "tk-o f FrenchStereo"]
    assert out["sent"][-1] == {"play_id": "p3", "audio": "2"}


def test_a_refused_change_answered_after_the_panel_went_is_said_all_the_same() -> None:
    out = _run("keptOld", "closed")
    assert not out["open"] and out["toast"] == "That audio can’t be played. Kept the one you had."


def test_the_panel_says_a_change_to_someone_elses_play_is_for_this_play_only() -> None:
    out = _run("whose")
    assert out["other"] == "For this play only. Tobias’ choices stay as they are."
    assert out["own"] == "Maren’s choice, kept for Glass Orchard."
    # An episode's choice is kept for the whole show, under the name the person goes by.
    assert out["episode"] == "Maren K’s choice, kept for every episode of Glass Orchard."


def test_the_controls_go_while_the_panel_is_over_them() -> None:
    assert _run("under") == {"open": "ov tk-on", "closed": "ov"}


def test_a_back_key_the_browser_also_turns_into_history_back_is_taken_once() -> None:
    assert _run("backOnce") == {"before": "ov", "after": "ov hide", "prevented": True}


def test_back_in_the_browsers_history_never_leaves_the_page_while_a_film_is_up() -> None:
    out = _run("entries")
    assert out["playing"] >= 1 and out["after"] >= 1 and out["still"]


@pytest.mark.parametrize("how", ["key", "popstate"])
def test_back_closes_the_panel_and_leaves_the_film_and_its_controls(how: str) -> None:
    out = _run("back", how)
    assert out == {"gone": True, "sent": 0, "ov": "ov", "held": "b3"}


def test_the_remotes_rewind_key_and_a_named_next_track_key_work() -> None:
    assert _run("keys") == {"back": 10, "asked": ["next"]}


def test_a_browsers_own_back_reaches_the_player() -> None:
    out = _run("popstate")
    assert out == {"before": "ov", "after": "ov hide", "playing": True}


def test_a_click_on_the_bar_goes_to_that_place() -> None:
    assert _run("seek") == {"to": 720, "playing": True}


def test_a_phone_taking_over_is_told_and_the_tv_comes_back_to_the_same_screen() -> None:
    out = _run("takeover", "phone")
    assert out["during"]["toast"] == "tvx-toast on"
    assert out["during"]["said"] == (
        "<b>Tobias</b> sent <em>Dune &#60;Part Two&#62;</em> from their phone"
    )
    # The app's screens are out of the page while the film plays.
    assert out["during"]["page"] == "tv-page" and not out["during"]["up"]
    assert out["page"] == "is-app" and out["up"] and out["top"] == "detail"
    assert out["focused"] and out["refocused"] == out["focused"]


def test_a_film_the_tv_started_itself_brings_no_toast() -> None:
    assert _run("takeover", "tv")["during"]["toast"] == "tvx-toast"
