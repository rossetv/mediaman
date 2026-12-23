"""A title's screen on the TV (static/js/tv/title.js) over the titles the web page's tests use:
its one button and line, its season tiles and panel, what a press sends and when it reads how the
title stands again."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_title_page_harness.js"
FIXTURES = json.loads((Path(__file__).parent / "js" / "title_fixtures.json").read_text())["titles"]


# What was asked for is said as Find's list says it.
_ON_TV = {"Out 14\xa0Mar 2027": "Coming 14\xa0March 2027"}


def _run(scenario: str, *more: str | int):
    args = (scenario, *map(str, more))
    result = run_node(HARNESS, *args, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_button_and_its_line_say_what_the_web_page_does_in_the_tvs_words(name: str) -> None:
    out = _run("words", name)
    # A title with nothing to do on it still has one button to stand on: it goes back.
    assert out["button"] == _ON_TV.get(out["web"], out["web"] or "Back")
    assert out["at"] == ["main", out["button"]]
    if out["webLine"]:
        assert out["line"] == out["webLine"].replace(
            "You’ll get an email when it’s ready.", "You’ll find it under Find when it’s ready."
        )
    else:
        assert out["line"] == "" or out["line"].endswith("left")
    assert out["errors"] == []


def test_with_downloads_off_what_is_looked_for_is_on_hold_as_in_finds_list() -> None:
    assert _run("words", "ttl_lost", "", "off")["button"] == "On hold"
    # One only to come out waits for its day, whatever downloads do.
    assert _run("words", "ttl_soon_asked", "", "off")["button"].startswith("Coming ")


def test_the_tv_tells_an_admin_and_a_viewer_alike_what_is_being_got() -> None:
    admins, viewers = _run("words", "ttl_stuck", "admin"), _run("words", "ttl_stuck")
    assert admins == viewers
    assert admins["button"] == "Getting it"


def test_a_lost_film_is_told_of_at_the_tv_and_got_again_only_on_the_web() -> None:
    out = _run("words", "ttl_none", "lost")
    assert (out["web"], out["button"]) == ("Get it again", "Back")
    assert out["line"] == "Its file is lost."


def test_ok_on_what_is_being_got_asks_nothing_of_anybody() -> None:
    out = _run("needs", "ttl_stuck", "other")
    assert (out["button"], out["errors"]) == ("Getting it", [])
    assert out["toast"].startswith("Quarry")


@pytest.mark.parametrize(
    ("stuck", "who", "answers"),
    [("doubt", "admin", True), ("other", "admin", False), ("doubt", "viewer", False)],
)
def test_ok_on_a_season_in_question_says_where_it_is_answered_too(
    stuck: str, who: str, answers: bool
) -> None:
    out = _run("needsSeason", stuck, who)

    assert out["errors"] == [] and out["toast"].startswith("Season 1: ")
    assert out["toast"].endswith("Answer it in Downloads on your phone.") is answers


@pytest.mark.parametrize("name", ["ttl_none", "ttl_coming", "ttl_here", "ttl_lost", "ttl_room"])
def test_the_button_has_the_icon_the_web_s_has(name: str) -> None:
    out = _run("words", name)
    assert out["icon"] is bool(out["wants"])


def test_the_button_is_one_element_from_get_to_play_and_keeps_the_focus() -> None:
    out = _run("getToPlay")
    assert out["asked"]["buttons"] == ["Get it", "Not now"]
    assert out["sent"] == [{"media_type": "movie", "tmdb_id": 501, "title": "Quarry"}]
    assert [s["button"] for s in out["steps"]] == ["Get this film", "34% · 12 min left", "Play"]
    assert all(s["same"] and s["focused"] for s in out["steps"])
    assert out["errors"] == []


def test_get_the_whole_show_sends_no_list_of_seasons_so_that_later_ones_come_too() -> None:
    out = _run("ask", "whole")
    assert out["button"] == "Get the whole show"
    # Everything ticked and the button in focus: OK twice asks.
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (3, "Get the whole show")
    assert out["at"][0] == "btn"
    assert out["sent"] == [{"media_type": "tv", "tmdb_id": 601, "title": "Harbour Lights"}]
    assert out["errors"] == []


def test_a_pick_of_seasons_sends_just_those() -> None:
    out = _run("ask", "pick")
    assert out["row"] == ["row", "Season 2"]
    assert (out["unticked"]["ticked"], out["unticked"]["button"]) == (2, "Get 2 seasons")
    assert out["sent"] == [
        {
            "media_type": "tv",
            "tmdb_id": 601,
            "title": "Harbour Lights",
            "search_seasons": [1, 3],
            "monitored_seasons": [1, 3],
        }
    ]
    assert out["errors"] == []


def test_every_season_of_a_show_already_followed_is_asked_for_by_name() -> None:
    out = _run("ask", "tracked")
    assert out["panel"]["button"] == "Get 3 seasons"
    assert out["sent"][0]["search_seasons"] == [1, 2, 3]
    assert "monitored_seasons" not in out["sent"][0]


def test_a_show_of_one_season_has_its_tile_and_asks_by_a_question() -> None:
    out = _run("seasons", 1)
    assert out["tiles"] == 1 and out["panel"] is None
    assert out["dialog"]["title"] == "Get Season 1?"
    assert out["closed"][0] == "main" and out["end"] == ["tile", "Season 1"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("n", "ticked", "button"), [(5, 5, "Get the whole show"), (60, 1, "Get Season 1")]
)
def test_the_panel_of_seasons_walks_every_row_and_back_to_its_button(
    n: int, ticked: int, button: str
) -> None:
    out = _run("seasons", n)
    assert out["tiles"] == n and len(out["panel"]["rows"]) == n
    # A long show starts at its first season alone.
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (ticked, button)
    assert out["at"] == ["btn", button]
    assert out["last"] == ["row", f"Season {n}"] and out["top"] == ["row", "Season 1"]
    assert out["back"] == ["btn", button]
    assert out["closed"][0] == "main" and out["end"] == ["tile", f"Season {n}"]
    assert out["errors"] == []


def test_down_goes_tiles_episodes_cast_and_back() -> None:
    out = _run("walk")
    button = ["main", "Play S2 E1"]
    zones = [at[0] for at in out["walk"]]
    assert zones == ["main", "tile", "episode", "cast", "episode", "tile", "main"]
    assert out["walk"][0] == button == out["walk"][-1]
    assert out["walk"][1] == out["walk"][5]
    assert out["errors"] == []


def test_the_content_under_the_tiles_follows_the_focus() -> None:
    out = _run("walk")
    seen = {under["at"][1]: under for under in out["under"]}
    # A season not here says where it stands, and no episodes are drawn under it.
    assert seen["Season 1"]["words"].startswith("Season 1Evicted yesterday to make room")
    assert "Press OK to get it back." in seen["Season 1"]["words"]
    assert seen["Season 1"]["episodes"] == []
    assert "34% · 12 min left" in seen["Season 4"]["words"]
    # A season partly here shows what is here, and each episode that is not in its place.
    assert seen["Season 3"]["words"] == ""
    assert "Low Water | On its way" in seen["Season 3"]["episodes"]
    assert any(e.startswith("Episode 10 | Out 2") for e in seen["Season 3"]["episodes"])
    assert dict(out["tiles"]) == {
        **dict(out["tiles"]),
        "Season 1": "Evicted yesterday",
        "Season 2": "8 episodes",
        "Season 3": "6 of 10 here",
        "Season 4": "34% · 12 min left",
        "Season 6": "Waiting its turn",
        "Season 7": "Waiting for space",
    }


def test_ok_on_a_season_not_here_asks_and_gets_it() -> None:
    out = _run("tileOk")
    assert out["dialog"]["title"] == "Get Season 1 back?"
    assert out["dialog"]["buttons"] == ["Get it back", "Not now"]
    assert out["sent"] == [
        {"media_type": "tv", "tmdb_id": 601, "title": "Harbour Lights", "search_seasons": [1]}
    ]
    assert out["after"] == ["tile", "Season 1"]
    assert out["errors"] == []


def test_the_screen_goes_by_how_the_title_stands_not_by_the_old_fields() -> None:
    out = _run("oldFields")
    assert out["button"] == "Get the whole show"
    assert out["buttons"] == ["Get the whole show"]
    assert [words for _, words in out["tiles"]] == ["Not here", "Not here", "Out 14\xa0Mar 2027"]
    assert "evicted" not in out["line"].lower()
    assert out["film"]["button"] == "Get this film" and "Evicted" not in out["film"]["line"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("how", "reads"),
    [
        ("nothing", 0),
        ("coming", 12),
        ("searching", 2),
        ("off", 2),
        ("starting", 6),
        ("covered", 0),
        ("film", 0),
        ("hidden", 0),
        ("plex", 2),
    ],
)
def test_how_the_title_stands_is_read_only_while_it_may_change_and_is_seen(
    how: str, reads: int
) -> None:
    out = _run("reads", how)
    assert out["reads"] in ((reads,) if how == "starting" or not reads else (reads - 1, reads))
    # The whole title is read once: `now` alone is read again.
    assert out["whole"] == 1
    if how == "hidden":
        assert out["shown"] == 1
    assert out["errors"] == []


def test_a_title_nobody_can_look_for_yet_says_why_before_and_after_it_is_asked_for() -> None:
    out = _run("setup")
    sentence = "Downloading is not set up yet. An admin has to finish it."
    assert out["before"] == {
        "button": "Get this film",
        "line": sentence,
        "buttons": ["Get this film"],
    }
    assert out["dialog"]["text"] == sentence
    assert out["toast"] == sentence
    for seen in (out["after"], out["reload"]):
        assert (seen["button"], seen["line"]) == ("Not looking yet", sentence)
    assert out["errors"] == []


def test_a_press_the_server_turns_down_says_why_under_the_title() -> None:
    out = _run("refused")
    assert out["button"] == "Get this film" and out["at"] == ["main", "Get this film"]
    assert "mediaman said no" in out["line"] and "Press OK to try again." in out["line"]
    assert out["error"] is True


def test_an_evicted_film_comes_back_by_re_download() -> None:
    out = _run("back")
    assert out["button"] == "Get it back"
    assert out["dialog"]["title"] == "Get it back?"
    assert out["sent"]["request"] == 0
    assert out["sent"]["again"] == [{"title": "Quarry", "tmdb_id": 501}]


@pytest.mark.parametrize("how", ["arrived", "opened"])
def test_a_film_that_is_back_resumes_where_it_was_left_and_offers_to_start_over(how: str) -> None:
    out = _run("kept", how)
    assert out["buttons"] == ["Play", "Start over"]
    assert out["line"] == "Your place is kept, 41\xa0min\xa0in."
    assert out["plays"] == [2460, 0]
    assert out["errors"] == []


def test_a_film_watched_to_its_end_elsewhere_keeps_no_place() -> None:
    out = _run("kept", "finished")
    assert out["buttons"] == ["Play"] and out["plays"] == [None]
    assert out["errors"] == []


def test_a_deleted_season_says_so_to_an_admin_and_offers_to_bring_it_back() -> None:
    said = _run("removed")
    assert "Deleted." in said
    assert "Press OK to get it back." in said


def test_a_deleted_season_is_unticked_among_the_seasons_to_get_and_says_why() -> None:
    out = _run("deletedInPanel")
    assert out["panel"]["notes"][0] == "Deleted by an admin"
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (2, "Get 2 seasons")
    assert out["sent"][0]["search_seasons"] == [2, 3]
    assert out["button"] == "Get Season 1 back"
    assert out["dialog"]["title"] == "Get Season 1 back?"
    assert out["dialog"]["text"].startswith("Deleted by an admin.")
    assert out["errors"] == []


def test_a_show_an_admin_deleted_is_asked_to_come_back_whole() -> None:
    out = _run("allDeleted")
    assert (out["button"], out["tile"]) == ("Get it back", "Deleted")
    assert out["dialog"]["title"] == "Get it back?"
    assert out["sent"][0]["search_seasons"] == [1, 2, 3]
    assert out["errors"] == []


def test_a_viewer_is_told_why_a_deleted_show_has_nothing_and_a_tile_keeps_its_number() -> None:
    out = _run("viewerDeleted")
    assert out["button"] == "Back"
    assert out["line"] == "An admin deleted this show, and only an admin can bring it back."
    assert out["tile"] == "41% · 12 min left"
    assert out["errors"] == []


def test_a_title_with_nothing_on_its_way_is_read_as_the_tv_comes_back_from_standby() -> None:
    assert _run("standby") == [0, 1]


def test_an_episode_is_played_from_where_the_server_says_it_was_left() -> None:
    assert _run("keptEpisode") == {"plays": [900, 900], "errors": []}


@pytest.mark.parametrize("after_ms", [300, 2000])
def test_play_asks_again_at_once_after_the_film_that_came_is_backed_out_of(after_ms: int) -> None:
    out = _run("playAgain", after_ms)
    assert out["mode"] != "idle" and out["left"] == "idle"
    assert (out["plays"], out["errors"]) == (2, [])


def test_a_film_that_comes_before_the_answer_does_not_hold_play_either() -> None:
    out = _run("playAgain", 300, "early")
    assert (out["left"], out["plays"], out["errors"]) == ("idle", 2, [])


def test_a_press_still_under_way_asks_once_and_says_so_when_no_film_comes() -> None:
    out = _run("playNever")
    assert out["plays"] == 1 and "did not answer" in out["said"]
    assert (out["after"], out["errors"]) == (2, [])


@pytest.mark.parametrize("first", ["answered", "failing"])
def test_an_earlier_press_neither_frees_nor_accuses_a_later_one(first: str) -> None:
    out = _run("playLater", first)
    assert "did not answer" not in out["early"]
    assert out["plays"] == 2 and "did not answer" in out["said"]
    assert out["errors"] == []


def test_an_episode_that_does_not_play_says_why_on_its_card_and_on_ok() -> None:
    out = _run("unplayed")
    said = [
        "Not listed yet",
        "Plex isn’t set up",
        "Disk isn’t connected",
        "File can’t be found",
        "Filed as another show",
    ]
    assert out["out"][:5] == [[words, words + "."] for words in said]
    # one that is still looked for is not here
    assert out["out"][5][1] == "That one isn’t here yet."
    assert (out["buttons"], out["errors"]) == ([], [])


def test_down_from_a_films_one_button_lands_on_the_first_face_of_its_cast() -> None:
    assert _run("lone") == {"at": ["cast", "Ana Lund"], "errors": []}


@pytest.mark.parametrize(
    ("how", "said"),
    [("refused", "Only an admin can bring this back."), ("offline", "not answering")],
)
def test_a_re_download_turned_down_says_why_and_leaves_its_button(how: str, said: str) -> None:
    out = _run("againRefused", how)
    assert said in out["line"] and out["button"] == "Get it back"
    assert out["at"] == ["main", "Get it back"]
    # The press is followed by one read of how it stands; nothing is on its way to read for.
    assert out["reads"] == 1
    assert out["errors"] == []


def test_episodes_that_come_after_their_season_is_gone_are_not_drawn() -> None:
    out = _run("goneWhileAsked")
    assert out == {"asked": 1, "cards": 0, "at": ["tile", "Season 3"], "errors": []}


def test_a_title_opens_and_is_asked_for_on_a_tv_of_2016() -> None:
    out = _run("old")
    assert out["ttl_coming"]["button"] == "34% · 12 min left" and out["ttl_coming"]["reads"] >= 1
    assert out["ttl_mixed"]["tiles"] == 18
    assert out["ttl_coming"]["errors"] == [] and out["ttl_mixed"]["errors"] == []
