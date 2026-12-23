"""watch/languages.js under node: the player's language list and copies, and the languages over a
title's page."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "languages_harness.js"


def _run(*scenario: str):
    result = run_node(HARNESS, *scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_language_list_offers_try_again_after_every_failure_until_it_loads() -> None:
    steps = _run("tryAgain")
    assert [s["shows"] for s in steps] == ["failed"] + ["loading", "failed"] * 2 + [
        "loading",
        "languages",
    ]
    assert all(s["buttons"] == ["Try again"] for s in steps if s["shows"] == "failed")
    # A retry that fails again hands the keyboard to the new Try again, not the page.
    assert [s["focused"] for s in steps if s["shows"] == "failed"] == [False, True, True]
    # While it waits, and once the languages come, the keyboard is on the search.
    assert [s["at"] for s in steps if s["shows"] != "failed"] == ["lp-input"] * 4
    # The search names no count it does not know.
    assert {s["says"] for s in steps[:-1]} == {"Search languages"}
    assert steps[-1]["says"] == "Search 1 languages"


def test_a_copy_on_its_way_says_its_time_left_in_hours_and_minutes() -> None:
    assert _run("left") == {
        "0": " · <1m left",
        "45": " · about 45 min left",
        "60": " · about 1 h left",
        "340": " · about 5 h 40 min left",
    }


def test_a_copy_that_waits_for_room_says_making_room_only_while_titles_are_going() -> None:
    assert _run("waiting") == ["Waiting for space", "Making room"]


def test_on_a_titles_page_a_copy_there_is_no_room_for_says_so_before_and_after() -> None:
    out = _run("pageWaits")
    first = "Waits for room on the disk first"
    assert first not in out["fits"] and first in out["waits"]
    assert "titles may be removed" in out["waits"]
    # On a line of its own, where nothing cuts it off.
    assert out["lines"].count(first) == 1
    assert out["said"] == "Waiting for space"


def test_a_stuck_copy_says_mediaman_will_not_put_it_in_place() -> None:
    assert "mediaman won’t put it in place" in _run("stuck")


def test_a_copy_there_is_no_room_for_says_so_before_it_is_asked_for() -> None:
    out = _run("waitsForRoom")
    for told in out.values():
        assert ["room" in card for card in told["cards"]] == [False, True]
        assert "no room for it yet" in told["facts"]
    assert "titles may be removed" in out["on"]["facts"]
    assert "removed" not in out["off"]["facts"]


def test_a_copy_only_a_person_takes_says_why_on_its_card_and_before_it_is_asked_for() -> None:
    out = _run("takenOnlyByAPerson")
    why = "the downloads by ELSE so far were, or may be, of Another Show (2010)"
    assert [why in card for card in out["cards"]] == [False, True]
    assert why in out["facts"]


def test_on_a_titles_page_a_copy_only_a_person_takes_says_why_too() -> None:
    out = _run("pageTakenOnlyByAPerson")
    why = "the downloads by ELSE so far were, or may be, of Another Show (2010)"
    assert why not in out["first"] and why in out["second"]
    assert sum(why in line for line in out["lines"]) == 1


def test_a_failed_copy_search_says_mediaman_did_not_answer_or_the_servers_words() -> None:
    out = _run("searchFails")
    assert out["silent"][0] == "mediaman didn’t answer"
    assert out["told"][1] == "Not ready yet."


def test_over_a_title_three_languages_show_and_any_other_is_found_by_its_first_letters() -> None:
    out = _run("pageRows")
    # The household's two commonest, then this person's own: audio and subtitles, here or a press.
    assert out["rows"] == [
        ["en", "here", "here"],
        ["es", "get", "get"],
        ["pl", "get", "get"],
    ]
    # A language the title has and no row shows is named.
    assert out["rest"] == ["French is here too"]
    assert out["found"] == [["de", "get", "get"]]


def test_the_best_copy_says_what_it_loses_and_one_meant_press_asks_for_it_once() -> None:
    out = _run("pageAudio")
    assert "French audio will be lost." in out["before"]["says"][0]
    assert out["before"]["others"] == ["Show 1 other copy"]
    assert out["before"]["listed"] == 0
    # A press as the answer comes is not a yes; a double press asks once.
    assert out["tooSoon"] == 0
    assert out["sent"] == [["audio", {"language": "pl", "scope": "movie", "index": 0}]]
    assert out["rows"][2] == ["pl", "wait", "get"]
    # The title's page reads again how it stands.
    assert out["told"] == ["mediaman:poll:now"]


def test_another_copy_picked_from_the_others_says_its_own_loss_and_is_the_one_asked() -> None:
    out = _run("pageAudio", "pick")
    assert "English and French audio will be lost." in out["before"]["after"][0]
    assert [body["index"] for _, body in out["sent"]] == [1]


def test_a_season_s_languages_are_got_for_every_episode_of_it() -> None:
    out = _run("pageSeason")
    assert "every episode of Season 3" in out["note"][0]
    assert out["asked"].endswith("?scope=season")
    # Here is what every episode has; what only some have is said with how many.
    assert out["rows"][:3] == [["en", "here", "get"], ["fr", "get", "get"], ["pl", "get", "get"]]
    assert out["partly"] == "Audio on 2 of 4 episodes"
    assert out["rest"] == ["German is here too"]
    # The one that has them is passed over; a refusal is said with how far it got.
    assert out["stopped"]["posted"] == ["/api/watch/languages/42/subtitles"]
    assert out["stopped"]["said"].startswith("Subtitles are on 2 of 4 episodes. ")
    assert (out["stopped"]["is"], out["stopped"]["changes"]) == ("get", 1)
    # The next press goes on with the rest alone.
    assert out["over"] == {
        "said": "Subtitles are on every episode.",
        "is": "here",
        "posted": ["/api/watch/languages/43/subtitles", "/api/watch/languages/44/subtitles"],
    }
    # What the copy takes away, though the episode that plays next has none of it.
    assert out["loses"] == [
        "English audio will be lost, French audio will be lost in 2 of 4 episodes, "
        "what 1 more episode has could not be read."
    ]
    [audio] = out["audio"]
    assert audio.endswith("scope=season") and out["choice"] == 0


def test_episodes_that_could_not_be_read_are_said_to_be_and_given_nothing_they_have() -> None:
    out = _run("pageUnread")
    some, none = out["2"], out["0"]
    assert some["partly"] == "Subtitles on 2 of the 2 episodes read"
    assert some["note"].endswith("What 2 of its 4 episodes have could not be read.")
    assert none["note"].endswith("What its episodes have could not be read.")
    assert (some["loses"], none["loses"]) == (
        "What 2 more episodes have could not be read.",
        "What its episodes have could not be read.",
    )
    for read in (some, none):
        # Each is asked just before: only the one that lacks them is given some.
        assert read["added"] == {
            "posted": ["/api/watch/languages/44/subtitles"],
            "said": "Subtitles are on every episode.",
        }


def test_subtitles_are_added_once_at_the_press_and_another_match_can_be_taken() -> None:
    out = _run("pageSubtitles")
    assert out["added"]["sent"] == [["subtitles", {"language": "pl", "index": 0}]]
    assert out["added"]["row"] == ["pl", "get", "here"]
    assert out["added"]["changes"] == 1
    assert [body["index"] for _, body in out["sent"]] == [0, 1]
    assert out["searches"] == 1


def test_a_language_with_no_subtitles_found_adds_nothing_and_keeps_its_press() -> None:
    out = _run("pageNoSubtitles")
    assert out["said"] == "No subtitles found right now"
    assert out["row"] == ["pl", "get", "get"]
    assert out["sent"] == []
