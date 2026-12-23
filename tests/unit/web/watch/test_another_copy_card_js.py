"""The card of another copy under node: what it says and asks of the server as a swap goes on."""

from __future__ import annotations

import json
from pathlib import Path

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "another_copy_card_harness.js"


def _run(scenario: str):
    result = run_node(HARNESS, scenario, timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _modes(steps):
    return [mode for mode, _ in steps]


def test_a_press_is_the_whole_ask_and_the_steps_show_at_once() -> None:
    out = _run("press")
    assert out["before"]["title"] == "This file can’t play here"
    assert out["before"]["lines"] == ["Its Dolby Vision 5 picture needs a Dolby Vision screen."]
    assert out["before"]["buttons"] == ["Get another copy", "Back"]
    # Pressed twice, the server is asked once; the card holds the steps and the way to leave.
    assert out["calls"]["post"] == 1
    assert out["after"]["title"] == "Getting another copy"
    assert _modes(out["after"]["steps"]) == ["now", "next", "next"]
    assert "You can leave this page" in out["after"]["notes"][0]
    assert out["after"]["buttons"] == ["Back"]
    assert out["waiting"] == 1


def test_the_wait_for_a_copy_names_dolby_vision_where_that_is_why_the_file_cannot_play() -> None:
    out = _run("waitingWhy")
    assert out["dolby"] == ["No copy without Dolby Vision is available yet. Nothing was removed."]
    assert out["other"] == ["No copy that plays here is available yet. Nothing was removed."]


def test_a_done_with_a_reason_of_the_servers_says_it_and_one_with_none_says_the_usual_line() -> (
    None
):
    out = _run("doneWithReason")
    assert out["told"]["notes"] == ["A different copy is in place now. Nothing was replaced."]
    assert out["told"]["buttons"] == ["Play", "Back"]
    assert out["plain"]["notes"] == ["The new copy is in. It plays here now."]


def test_the_reason_the_player_gives_is_the_one_shown() -> None:
    assert _run("reasonOfThePlayer") == ["Its picture needs a screen this browser lacks."]


def test_the_steps_follow_the_server_to_the_new_copy_and_polling_stops() -> None:
    out = _run("toTheEnd")
    assert [_modes(s) for s in out["steps"]] == [
        ["now", "next", "next"],
        ["done", "now", "next"],
        ["done", "done", "now"],
        ["done", "done", "done"],
    ]
    assert out["done"]["title"] == "Another copy is ready"
    assert out["done"]["buttons"] == ["Play", "Back"]
    assert out["waiting"] == 0
    # Play starts the title again and takes the card away.
    assert out["after"] == {"shown": None, "play": 1}


def test_a_swap_already_under_way_shows_its_steps_and_asks_for_nothing_again() -> None:
    out = _run("underWay")
    assert _modes(out["shown"]["steps"]) == ["done", "now", "next"]
    assert out["posts"] == 0 and out["back"] == 1 and out["waiting"] == 1


def test_a_copy_that_waits_for_room_is_not_said_to_be_downloading() -> None:
    out = _run("waitsForRoom")
    assert _modes(out["first"]) == _modes(out["then"]) == ["done", "now", "next"]
    assert "Waiting for space" in out["first"][1][1] and "Downloading" in out["then"][1][1]
    assert out["waited"] == out["after"], "nobody waits for it by the second"
    poor = out["poor"]
    assert poor["line"] == poor["short"] == "Another copy waits for space"


def test_a_swap_given_up_on_says_why_and_offers_to_try_again() -> None:
    shown = _run("gaveUp")
    assert "No copy that came could be used." in shown["lines"]
    assert shown["buttons"] == ["Try again", "Back"]


def test_each_end_says_what_happened_and_only_offers_the_way_back() -> None:
    out = _run("end")
    said = {
        step: (v["shown"]["title"], " ".join(v["shown"]["lines"] + v["shown"]["notes"]))
        for step, v in out.items()
    }
    assert (
        "checks again daily" in said["waiting"][1] and "Nothing was removed" in said["waiting"][1]
    )
    assert "finish" in said["retry"][0] and "tries again daily" in said["retry"][1]
    assert "as many times as mediaman allows" in said["limit"][1]
    assert "nowhere to get another copy" in said["not_in_arr"][1]
    for v in out.values():
        assert v["shown"]["buttons"] == ["Back"] and v["waiting"] == 0


def test_a_closed_card_stops_asking_and_draws_nothing_more() -> None:
    assert _run("closed") == {"shown": None, "waiting": 0, "gets": 1}


def test_a_page_nobody_looks_at_asks_nothing_until_it_is_looked_at_again() -> None:
    out = _run("hidden")
    assert out["waitingHidden"] == 1  # the wait set before it was hidden
    assert out["getsHidden"] == 2  # ...ends with one more ask, and no more are set
    assert out["waitingAfter"] == 0
    assert out["gets"] == 3
    assert out["steps"] == ["done", "now", "next"]


def test_a_press_the_server_refuses_puts_the_offer_back_with_what_went_wrong() -> None:
    out = _run("refused")
    assert out["buttons"] == ["Get another copy", "Back"]
    assert out["error"] and out["title"] == "This file can’t play here"


def test_a_press_that_never_arrived_puts_the_offer_back_once_nothing_is_under_way() -> None:
    out = _run("lostPress")
    assert out["buttons"] == ["Get another copy", "Back"] and out["error"]


def test_a_press_without_an_answer_goes_on_when_the_swap_is_under_way() -> None:
    assert _run("lostPressButUnderWay") == ["done", "now", "next"]


def test_a_server_that_cannot_be_asked_still_lets_the_swap_be_offered() -> None:
    assert _run("stateDown")["buttons"] == ["Get another copy", "Back"]


def test_the_press_own_answer_says_an_end_with_no_wait_for_the_next_ask() -> None:
    out = _run("pressAnsweredAtOnce")
    assert out["shown"]["title"] == "Swapped as often as allowed" and out["waiting"] == 0


def test_an_end_the_server_explains_is_said_in_its_words_and_the_general_ones_go() -> None:
    out = _run("endInTheServersWords")
    for step in ("retry", "not_in_arr"):
        assert out[step]["lines"] == ["The server said so."]
    assert out["not_in_arr"]["notes"] == []
    # What the server says of waiting is not what the card says: the card's words stay.
    assert "Nothing was removed" in out["waiting"]["lines"][0]


def test_a_host_that_is_a_card_already_is_drawn_into_without_a_card_of_its_own() -> None:
    out = _run("bare")
    assert out["class"] == "copy-card is-bare" and out["buttons"] == ["Get another copy", "Back"]


def test_following_with_no_card_says_each_change_of_the_swap_once() -> None:
    assert _run("follows") == ["offer", "run-looking", "done"]


def test_a_failed_play_finding_the_swap_done_offers_another_copy_and_a_later_done_is_new() -> None:
    out = _run("failedAfterDone")
    assert out["offered"]["lines"] == ["The new copy didn’t play here either."]
    assert out["offered"]["buttons"] == ["Get another copy", "Back"]
    assert out["waitingOffered"] == 0
    # The press shows the steps, and the done the server still holds is not the new swap's end.
    assert out["posts"] == 1 and out["pressed"] == "Getting another copy"
    assert _modes(out["replacing"]) == ["done", "done", "now"]
    assert out["ready"]["title"] == "Another copy is ready"
    assert out["ready"]["buttons"] == ["Play", "Back"]


def test_a_done_swap_is_the_ready_card_where_no_play_has_failed() -> None:
    assert _run("doneNotFailed")["title"] == "Another copy is ready"


def test_the_second_press_at_the_limit_is_said_to_be_the_limit() -> None:
    out = _run("failedAtTheLimit")
    assert out["title"] == "Swapped as often as allowed" and out["buttons"] == ["Back"]


def test_a_download_is_asked_about_every_thirty_seconds_and_the_rest_every_three() -> None:
    assert _run("cadence") == {"looking": 3000, "downloading": 30000, "replacing": 3000}


def test_a_step_the_server_no_longer_has_is_not_left_standing() -> None:
    out = _run("stepGoneAway")
    assert out["before"] == "Getting another copy"
    assert out["shown"]["title"] == "This file can’t play here"
    assert out["shown"]["buttons"] == ["Get another copy", "Back"] and out["waiting"] == 0


def test_a_title_at_the_most_replacements_opens_on_the_limit_but_a_swap_just_finished_is_ready() -> (
    None
):
    out = _run("spentDone")
    assert out["opened"]["title"] == "Swapped as often as allowed"
    assert out["opened"]["buttons"] == ["Back"] and out["opened"]["waiting"] == 0
    assert out["finished"]["title"] == "Another copy is ready"


def test_the_offer_promises_a_copy_without_dolby_vision_only_for_a_dolby_vision_file() -> None:
    out = _run("offerNotes")
    assert out["dolby"] == [
        "Get another copy replaces it with a copy without Dolby Vision that plays here."
        " It takes a few minutes."
    ]
    assert out["other"] == [
        "Get another copy fetches a different copy of this title. It takes a few minutes."
    ]


def test_a_retry_says_nothing_was_removed_unless_the_servers_words_say_where_the_old_file_is() -> (
    None
):
    out = _run("retryReasons")
    assert out["plain"]["notes"] == ["Nothing was removed."]
    assert out["old"]["notes"] == []


def test_a_swap_pressed_elsewhere_for_the_title_is_picked_up_by_the_card_offering_it() -> None:
    out = _run("pressElsewhere")
    assert out["before"] == "This file can’t play here"
    assert out["after"] == "Getting another copy" and out["buttons"] == ["Back"]


def test_the_sheet_says_the_copy_is_in_as_the_ready_notice_does() -> None:
    assert _run("noticed") == {
        "asked": 1,
        "title": "Another copy is ready",
        "listening": 0,
        "again": 1,
    }
