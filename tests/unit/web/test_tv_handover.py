"""The TV app through restarts, reloads and films: it comes back to the same screen and card, picks
up what played first, and loads a new version only while nobody is using it. Run beside the real
tv.js and the app's files, under node, against a fake mediaman."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "handover", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_restart_mid_play_picks_up_the_tvs_own_play_with_its_place_and_tracks() -> None:
    out = _run("restartMidPlay")
    assert out["played"] == ["101"] and out["tracks"] == [{"play_id": "p1", "audio": "2"}]
    # Sent as each play began, and kept through the polls that left it out, as are the play's
    # own details.
    assert out["tickets"] < out["polls"] // 2 and out["full"] < out["polls"] // 2
    # The ticket of the play as it is after the audio change, from where it got to.
    assert out["asked"]["ticket"] == "ticket-p2" and out["asked"]["what"] == "resume"
    assert round(out["asked"]["position_s"]) == out["at"]
    assert out["resumed"]["via"] == "tv" and out["resumed"]["loaded"]
    # The player shows the tracks it went on with: French, and the subtitles chosen.
    assert out["on"] == [
        "FrenchStereo",
        "EnglishHard of hearing",
        "OriginalAs it is, where the TV plays it",
    ]
    assert out["toasts"] == []
    back = out["back"]
    assert back["up"] and back["top"] == "title" and back["focused"] == back["button"]
    assert out["errors"] == []


def test_a_page_from_before_the_app_picks_up_its_film_and_then_shows_the_app() -> None:
    out = _run("oldPage")
    assert out["first"] == ["poll", "ask"]
    assert out["during"] == {"up": False, "playing": True, "top": None}
    assert out["up"] and out["top"] == "home" and out["focused"] == "movie-101"
    assert out["reloads"] == 0 and out["toasts"] == [] and out["errors"] == []


@pytest.mark.parametrize(("chosen", "then"), [("none", "who"), ("chosen", "home")])
def test_whos_watching_never_comes_before_a_film_being_picked_up(chosen: str, then: str) -> None:
    out = _run("coldPicker", chosen)
    # Through the whole pick-up the app is neither up nor open on any screen.
    assert out["seen"] == ["-"] and out["asked"] and out["beforeMe"]
    assert out["up"] and out["top"] == then
    assert out["picks"] == (2 if then == "who" else 0)


@pytest.mark.parametrize("how", ["menu", "phone", "playing"])
def test_a_new_version_waits_while_the_app_is_in_use(how: str) -> None:
    out = _run("version", how)
    assert out["last"] == 0


@pytest.mark.parametrize("how", ["key", "left"])
def test_a_new_version_waits_for_thirty_seconds_without_a_key(how: str) -> None:
    out = _run("version", how)
    assert (out["early"], out["later"], out["last"]) == (0, 0, 1)


def test_a_new_version_reloads_a_tv_left_on_search_with_words_in_its_field() -> None:
    out = _run("version", "search")
    assert (out["early"], out["later"], out["last"]) == (0, 1, 1)
    assert [r["name"] for r in out["marker"]["route"]] == ["home", "title", "search"]


def test_a_new_version_reloads_an_idle_app_with_its_screen_kept_first() -> None:
    out = _run("version", "idle")
    assert (out["early"], out["later"]) == (0, 1)
    assert [r["name"] for r in out["marker"]["route"]] == ["home", "title"]


def test_after_a_reload_the_title_opens_on_the_button_it_was_on_once_it_has_come() -> None:
    out = _run("returnTitle")
    assert out["reloads"] == 1 and out["reloadsAgain"] == 0
    assert out["was"] == "Start over"
    assert out["top"] == "title" and out["focused"] == "Start over" and out["entries"] == 2


@pytest.mark.parametrize("changed", [(), ("changed",)])
def test_after_a_reload_home_opens_on_the_card_it_was_on(changed: tuple[str, ...]) -> None:
    # Found by what it is, though a card came before it meanwhile.
    out = _run("returnHome", *changed)
    assert out["was"] == "movie-105"
    assert out["top"] == "home" and out["focused"] == "movie-105"
    assert out["moved"] == "translateY(-810px)"


def test_after_a_film_home_reads_its_rows_again_and_keeps_the_focus_on_its_card() -> None:
    out = _run("afterFilm", "films")
    assert out["during"] is False and out["up"]
    assert out["focused"] == "movie-104" and out["same"]
    assert out["rows"][0] == ["movie-104 0.3", "movie-101 0.4", "movie-102 0.1", "movie-108 0.9"]
    assert out["bars"] == ["30%", "40%", "10%", "90%"]
    assert out["errors"] == []


def test_after_a_film_that_left_continue_watching_the_focus_takes_the_card_in_its_place() -> None:
    out = _run("afterFilm", "continue")
    assert out["ref"] == "movie-101" and out["focused"] == "movie-102"
    assert out["rows"][0] == ["movie-102 0.1", "movie-108 0.9"]
    assert out["errors"] == []


def test_after_a_film_a_row_that_came_late_keeps_what_it_showed() -> None:
    out = _run("afterFilm", "late")
    assert out["rows"][0] == ["movie-101 0.4", "movie-102 0.1"]
    assert out["focused"] == "movie-101" and out["errors"] == []


@pytest.mark.parametrize("how", ["at once", "late"])
def test_home_after_a_film_shows_its_rows_as_they_are_now_and_moves_no_more(how: str) -> None:
    out = _run("settledAfterFilm", how)
    # Continue watching came above the card played: Home shows once, already with it.
    assert out["seen"] == ["Continue watching|Films translateY(-810px)"]
    assert out["top"] == "home" and out["focused"] == out["ref"] == "movie-104"
    assert out["transition"] == ""
    assert out["errors"] == []


def test_home_shown_before_its_slow_read_after_a_film_gets_its_drift_back() -> None:
    out = _run("settledAfterFilm", "slow")
    assert out["seen"][-1] == "Continue watching|Films translateY(-810px)"
    # The fade in done, Home's own transitions, of its drift against burn-in, are back.
    assert out["transition"] == ""
    assert out["errors"] == []


def test_a_phone_taking_over_is_told_once_and_the_tvs_own_play_never() -> None:
    out = _run("toasts")
    # Sent over the app; its tracks, its next episode, a restart; the TV's own; a phone over it.
    assert out["said"] == [1, 1, 1, 1, 1, 2]
    assert out["words"][1] == "<b>tobias</b> sent <em>Dune</em> from their phone"
