"""A title's screen on the TV (static/js/tv/title.js) over the titles the web page's tests use:
its one button and line, its season tiles and panel, what a press sends and when it reads how the
title stands again."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "tv_title_page_harness.js"
FIXTURES = json.loads((Path(__file__).parent / "js" / "title_fixtures.json").read_text())["titles"]


def _run(scenario: str, *more: str | int):
    args = (scenario, *map(str, more))
    return run_harness(HARNESS, *args, node_args=("--expose-internals",), timeout=60)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_button_and_its_line_say_what_the_web_page_does_in_the_tvs_words(name: str) -> None:
    out = _run("words", name)
    # A title with nothing to do on it still has one button to stand on: it goes back.
    assert out["button"] == (out["web"] or "Back")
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
    assert _run("words", "ttl_soon_asked", "", "off")["button"].startswith("Out ")


def test_the_tv_tells_an_admin_and_a_viewer_alike_what_is_being_got() -> None:
    admins, viewers = _run("words", "ttl_stuck", "admin"), _run("words", "ttl_stuck")
    assert admins == viewers
    assert admins["button"] == "Getting it"


def test_a_lost_film_is_told_of_at_the_tv_and_got_again_only_on_the_web() -> None:
    out = _run("words", "ttl_none", "lost")
    assert (out["web"], out["button"]) == ("Get it again", "Back")
    assert out["line"] == "Its file is lost."


def test_ok_on_a_held_title_or_season_sends_nobody_off_to_answer_for_it() -> None:
    title, season = _run("needs", "ttl_stuck", "doubt"), _run("needsSeason", "doubt", "admin")

    assert (title["errors"], season["errors"]) == ([], [])
    assert title["toast"] and season["toast"].startswith("Season 1: ")
    assert "phone" not in title["toast"] + season["toast"]


def test_ok_on_what_is_being_got_asks_nothing_of_anybody() -> None:
    out = _run("needs", "ttl_stuck", "other")
    assert (out["button"], out["errors"]) == ("Getting it", [])
    assert out["toast"].startswith("Quarry")


@pytest.mark.parametrize(
    ("found", "said"),
    [
        ("found", "The new copy is in."),
        ("none", "No other copy was found yet. The one you have stays."),
    ],
)
def test_another_copy_asked_for_on_the_title_page_is_followed_to_its_end(
    found: str, said: str
) -> None:
    out = _run("wrong", found)
    assert out["errors"] == []
    assert out["buttons"][-1] == "Wrong film or language" and out["at"][0] == "main"
    assert out["dialog"]["buttons"] == ["Get another copy", "Back"]
    assert out["said"].startswith("Looking for another copy")
    # While one is looked for it says so, also opened anew, and offers no second one.
    for shown in (out["looking"], out["anew"]):
        assert shown["line"] == "Looking for another copy."
        assert "Wrong film or language" not in shown["buttons"]
    assert out["looking"]["at"] == "main"
    assert (out["hidden"], out["left"], out["after"]) == (0, 0, 0)
    if found == "found":
        assert out["coming"]["line"].startswith("Another copy")
        assert "Wrong film or language" not in out["coming"]["buttons"]
    assert out["end"]["line"] == said
    assert out["end"]["button"] in ("Play", "Resume")
    assert out["end"]["buttons"][-1] == "Wrong film or language"


@pytest.mark.parametrize("name", ["ttl_none", "ttl_coming", "ttl_here", "ttl_lost", "ttl_room"])
def test_the_button_has_the_icon_the_web_s_has(name: str) -> None:
    out = _run("words", name)
    assert out["icon"] is bool(out["wants"])


def test_the_button_is_one_element_from_get_to_play_and_keeps_the_focus() -> None:
    out = _run("getToPlay")
    assert out.get("asked") is None
    assert out["sent"] == [{"media_type": "movie", "tmdb_id": 501, "title": "Quarry"}]
    assert [s["button"] for s in out["steps"]] == ["Get this film", "34% · 12 min left", "Play"]
    assert all(s["same"] and s["focused"] for s in out["steps"])
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("how", "said"), [("stopped", ""), ("shared", "Still coming. Someone else asked for it too.")]
)
def test_one_press_asks_once_and_stop_takes_it_back_without_ever_taking_the_focus(
    how: str, said: str
) -> None:
    out = _run("stop", how)
    assert out["asked"] == 1
    assert out["coming"][0][1:] == ["Stop"] and out["coming"][1] == "main"
    assert out["back"] == "main" and out["on"] == ["btn", "Stop"]
    assert out["sent"] == [{"key": "movie-501"}]
    assert out["said"] == said
    assert len(out["after"][0]) == 1 and out["after"][1] == "main"
    if how == "stopped":
        assert out["after"][0] == ["Get this film"]
        # OK is deaf only for a moment where Stop left Get under the focus.
        assert (out["atOnce"], out["later"]) == (1, 2)
    # Home is told that its Downloads row is old: of the Get, of the Stop, of the second Get.
    assert out["due"][:2] == [[True, True], [True, False]]
    assert out["errors"] == []


def test_get_the_whole_show_sends_no_list_of_seasons_so_that_later_ones_come_too() -> None:
    out = _run("ask", "whole")
    assert out["button"] == "Get the whole show"
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (3, "Get the whole show")
    assert out["at"] == ["row", "Season 1"]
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


def test_a_show_of_one_season_has_its_tile_and_is_asked_for_at_once() -> None:
    out = _run("seasons", 1)
    assert out["tiles"] == 1 and out.get("panel") is None and out.get("dialog") is None
    assert out["sent"] == 1
    assert out["closed"][0] == "main" and out["end"] == ["tile", "Season 1"]
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("n", "ticked", "button"), [(5, 5, "Get the whole show"), (60, 1, "Get Season 1")]
)
def test_the_panel_of_seasons_opens_on_its_list_and_walks_to_its_button(
    n: int, ticked: int, button: str
) -> None:
    out = _run("seasons", n)
    assert out["tiles"] == n and len(out["panel"]["rows"]) == n
    # A long show starts at its first season alone.
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (ticked, button)
    assert out["at"] == ["row", "Season 1"] and out["button"] == ["btn", button]
    assert out["last"] == ["row", f"Season {n}"] and out["top"] == ["row", "Season 1"]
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


@pytest.mark.parametrize(
    ("day", "tile"),
    [
        ("9 December", "Evicted 9\xa0Dec"),
        ("29 September 2025", "Evicted 29\xa0Sep 2025"),
    ],
)
def test_the_tile_of_an_evicted_season_says_its_day_in_short(day: str, tile: str) -> None:
    said = f"Evicted on {day} to make room for Saltmarsh."
    out = _run("evictedOn", said)
    assert out["tile"] == tile
    # The line under the tile has the room for all of it.
    assert out["line"].startswith(f"Season 1{said}")
    assert out["errors"] == []


@pytest.mark.parametrize(
    ("what", "tile", "line"),
    [
        ("unlisted", "Can’t ask yet", "Can’t be asked for yet"),
        ("filing", "34% · Can’t file yet", "Can’t be filed yet"),
        ("nearly", "E10 · Almost ready", "Episode 10 · Almost ready"),
    ],
)
def test_a_tile_says_in_shorter_words_what_it_has_no_room_for(
    what: str, tile: str, line: str
) -> None:
    out = _run("longSaid", what)
    assert out["tile"] == tile
    # The line under the focused tile has the room for all of it.
    assert line in out["line"]
    assert out["errors"] == []


def test_ok_on_a_season_not_here_asks_and_gets_it() -> None:
    out = _run("tileOk")
    assert out.get("dialog") is None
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
        ("coming", 6),
        ("nearly", 12),
        ("full", 12),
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


def test_where_nothing_can_be_asked_for_ok_says_why_and_sends_nothing() -> None:
    out = _run("setup")
    sentence = "Downloading is not set up yet. An admin has to finish it."
    assert out["before"] == {
        "button": "Get this film",
        "line": sentence,
        "buttons": ["Get this film"],
    }
    assert (out.get("dialog"), out["sent"]) == (None, 0)
    assert out["toast"] == sentence
    seen = out["reload"]
    assert (seen["button"], seen["line"]) == ("Not looking yet", sentence)
    assert out["errors"] == []


def test_a_press_the_server_turns_down_says_why_under_the_title() -> None:
    out = _run("refused")
    assert out["button"] == "Get this film" and out["at"] == ["main", "Get this film"]
    assert "mediaman said no" in out["line"] and "Press OK to try again." in out["line"]
    assert out["error"] is True


def test_a_crash_of_mediamans_own_is_blamed_on_nobody_else() -> None:
    out = _run("crashed")
    sorry = "Something went wrong. Try again in a moment."
    assert (out["play"], out["read"], out["errors"]) == (sorry, sorry, [])


def test_an_evicted_film_comes_back_by_re_download() -> None:
    out = _run("back")
    assert out["button"] == "Get it back"
    assert out.get("dialog") is None
    assert out["sent"]["request"] == 0
    assert out["sent"]["again"] == [{"title": "Quarry", "tmdb_id": 501}]


@pytest.mark.parametrize("how", ["arrived", "opened"])
def test_a_film_that_is_back_resumes_where_it_was_left_and_offers_to_start_over(how: str) -> None:
    out = _run("kept", how)
    assert out["buttons"] == ["Play", "Start over", "Wrong film or language"]
    assert out["line"] == "Your place is kept, 41\xa0min\xa0in."
    assert out["plays"] == [2460, 0]
    assert out["errors"] == []


def test_a_film_watched_to_its_end_elsewhere_keeps_no_place() -> None:
    out = _run("kept", "finished")
    assert out["buttons"] == ["Play", "Wrong film or language"] and out["plays"] == [None]
    assert out["errors"] == []


def test_a_deleted_season_reads_like_any_other_and_offers_to_bring_it_back() -> None:
    said = _run("removed")
    assert "Deleted" not in said
    assert "Press OK to get it back." in said


def test_a_deleted_season_is_unticked_among_the_seasons_to_get() -> None:
    out = _run("deletedInPanel")
    assert out["panel"]["notes"][0] == "8 episodes"
    assert (out["panel"]["ticked"], out["panel"]["button"]) == (2, "Get 2 seasons")
    assert out["sent"][0]["search_seasons"] == [2, 3]
    assert out["button"] == "Get Season 1 back"
    assert out.get("dialog") is None
    assert out["one"][0]["search_seasons"] == [1]
    assert out["errors"] == []


def test_a_show_an_admin_deleted_is_asked_to_come_back_whole() -> None:
    out = _run("allDeleted")
    assert (out["button"], out["tile"]) == ("Get it back", "Not here")
    assert out.get("dialog") is None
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
    [("refused", "Only an admin can bring this back."), ("offline", "mediaman didn’t answer")],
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


def test_after_asking_for_the_season_not_out_alone_the_line_offers_no_show() -> None:
    out = _run("askedNotOut")
    assert out["line"] == "Season 3 is asked for. You can get the others below."
    # A tile has no room for a month spelt out.
    assert out["tile"] == "Out 14\xa0Mar 2027"


def test_a_download_with_no_time_left_to_say_is_said_by_how_far_it_is() -> None:
    assert _run("untimed") == "34%"


def test_after_a_stop_the_episodes_no_longer_looked_for_say_so() -> None:
    out = _run("stopEpisodes")
    assert out["at"] == ["btn", "Stop"] and out["after"][0] == "main"
    assert out["said"][0] == ["Looking for it"]
    assert out["said"][1] == ["Not asked for"]
    assert out["reads"] == 1
    assert out["same"] and out["row"][0] == out["row"][1] and out["errors"] == []


def test_a_film_whose_disk_is_away_is_got_again_at_the_tv() -> None:
    out = _run("awayFilm")
    assert (out["before"]["button"], out["at"][0]) == ("Get it again", "main")
    assert (out["sent"], out["other"], out["errors"]) == ([{}], 0, [])
    assert out["after"]["button"] != "Get it again"


def test_get_a_season_again_asks_for_that_season_alone() -> None:
    out = _run("awayShow", "button")
    assert out["button"] == "Get Season 1 again"
    assert out["sent"] == [{"season": 1, "episodes": [2, 3]}]
    assert (out["asked"], out["errors"]) == (0, [])


def test_an_episode_whose_disk_is_away_is_marked_and_never_played() -> None:
    out = _run("awayShow", "episodes")
    assert out["away"] == [False, True, True]
    assert (out["next"], out["played"], out["errors"]) == (0, 0, [])
    assert out["toast"] == "This can’t be played right now."


def test_a_tile_says_in_words_it_has_room_for_that_its_season_cannot_be_played() -> None:
    assert dict(_run("awayShow", "button")["tiles"])["Season 1"] == "2 can’t play now"


def test_no_full_stop_is_put_after_an_ellipsis() -> None:
    out = _run("finding")
    assert "…" in out["said"] and "…." not in out["said"]
