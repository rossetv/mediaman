"""tv.js under node: the swap of a film that cannot play on the TV, offered and followed there."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_harness.js"
JS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js"


def _run(scenario: str, *args: str):
    result = run_node(
        HARNESS, "player", scenario, *args, node_args=("--expose-internals",), timeout=60
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_tv_offers_the_swap_with_one_button_and_follows_it_to_the_new_copy() -> None:
    out = _run("anotherCopy", "ok")
    offered = out["offered"]
    assert offered["buttons"] == ["Get another copy", "Back"]
    # The button that starts it has the focus; nothing is asked first.
    assert offered["held"] == "Get another copy"
    assert "Plex can’t convert it" in offered["says"]
    # A Dolby Vision 5 file has a rule for a copy that plays; the promise is made for that alone.
    assert "copy without Dolby Vision that plays here" in offered["says"]
    assert out["pressed"]["posts"] == [{}]
    assert "Getting another copy" in out["pressed"]["page"]["says"]
    assert out["pressed"]["page"]["buttons"] == ["Back"]
    assert "Downloading it" in out["downloading"]["says"]
    assert out["done"]["buttons"] == ["Play", "Back"]
    assert "Another copy is ready" in out["done"]["says"]
    # Once it ends, the server is asked no more; Play plays the title again.
    assert out["polledAfter"] == 0 and out["again"] == "again"


def test_a_film_whose_swap_is_done_and_still_cannot_play_is_offered_the_swap_again() -> None:
    out = _run("anotherCopyAgain")
    assert out["offered"]["buttons"] == ["Get another copy", "Back"]
    assert "play here either" in out["offered"]["says"] and out["polled"] == 0
    # The done the server still holds is not the new swap's end; the one after the steps is.
    assert "Getting another copy" in out["pressed"]["says"]
    assert "Replacing the old copy" in out["replacing"]["says"]
    assert out["ready"]["buttons"] == ["Play", "Back"]


def test_a_copied_original_that_fails_after_its_title_once_fell_back_is_offered_no_swap() -> None:
    assert "Get another copy" not in _run("anotherCopyAfterFellBack")["buttons"]


def test_the_tv_offers_a_swap_when_the_converted_stream_that_replaced_the_original_fails_too() -> (
    None
):
    left = _run("anotherCopyAfterConversion", "left")
    assert left["buttons"] == ["Get another copy", "Back"]
    assert "neither did a converted copy" in left["says"]
    # A film that never left its original and fails is told as before: try again.
    assert "Get another copy" not in _run("anotherCopyAfterConversion", "plain")["buttons"]


def test_the_tv_offers_a_swap_when_a_stream_the_server_converted_never_opens() -> None:
    out = _run("anotherCopyServerConverted", "browser_cannot_play")
    assert out["buttons"] == ["Get another copy", "Back"]


@pytest.mark.parametrize("why", ["image_subtitles", "cannot_level"])
def test_a_stream_converted_for_a_setting_the_viewer_holds_offers_no_swap(why) -> None:
    # The file is not blamed for what the viewer's own settings asked of it.
    assert "Get another copy" not in _run("anotherCopyServerConverted", why)["buttons"]


def test_the_tv_offers_no_swap_before_the_server_has_said_what_can_be_done() -> None:
    out = _run("anotherCopyBeforeAnswer")
    assert "Get another copy" not in out["waiting"]["buttons"]
    assert "This can’t be swapped" in out["answered"]["says"]
    assert out["answered"]["buttons"] == ["Back"]


def test_the_tv_asks_a_download_every_thirty_seconds_and_nothing_while_hidden() -> None:
    out = _run("anotherCopyPolling")
    assert out["within20s"] == 0 and out["within31s"] == 1
    assert out["hidden"] == 0 and out["shown"] == 1


def test_a_step_the_server_no_longer_has_gives_the_offer_back_on_the_tv() -> None:
    gone = _run("anotherCopyPolling")["gone"]
    assert gone["buttons"] == ["Get another copy", "Back"]


def test_a_file_plex_cannot_play_at_all_is_offered_the_swap_as_well() -> None:
    out = _run("anotherCopy", "plain")["offered"]
    assert out["buttons"] == ["Get another copy", "Back"]
    assert "Plex can’t play this file." in out["says"]
    assert "fetches a different copy of this title" in out["says"]
    assert "plays everywhere" not in out["says"] and "Dolby Vision" not in out["says"]


@pytest.mark.parametrize(
    ("step", "said"),
    [
        ("waiting", "No other copy yet"),
        ("retry", "The server said so."),
        ("limit", "Swapped as often as allowed"),
        ("not_in_arr", "The server said so."),
    ],
)
def test_each_end_of_the_swap_is_said_on_the_tv_with_only_the_way_back(step, said) -> None:
    out = _run("anotherCopyEnds", step)
    assert said in out["says"]
    assert out["buttons"] == ["Back"] and out["asked"] == 0 and out["posts"] == 0


def test_a_retry_says_nothing_was_removed_unless_the_server_says_where_the_old_file_is() -> None:
    assert "Nothing was removed." in _run("anotherCopyEnds", "retry")["says"]
    old = _run("anotherCopyEnds", "retry-old")["says"]
    assert "The old copy is still there." in old and "Nothing was removed" not in old


def test_a_swap_done_at_the_most_replacements_opens_on_the_limit_not_the_offer() -> None:
    out = _run("anotherCopyAtLimit")
    assert "Swapped as often as allowed" in out["says"] and out["buttons"] == ["Back"]


def test_the_wait_for_a_copy_names_dolby_vision_where_that_is_why_the_file_cannot_play() -> None:
    said = _run("anotherCopyEnds", "waiting-dolby")["says"]
    assert "No copy without Dolby Vision is available yet. Nothing was removed." in said
    assert "No copy that plays here" in _run("anotherCopyEnds", "waiting")["says"]


def test_a_swap_done_with_the_servers_own_words_says_them_on_the_tv() -> None:
    out = _run("anotherCopyDoneWhy")
    assert "A different copy is in place now." in out["says"]
    assert "The new copy is in" not in out["says"] and out["buttons"] == ["Play", "Back"]


def test_a_press_that_never_arrived_puts_the_offer_back_and_says_so() -> None:
    out = _run("anotherCopyLost")
    assert out["buttons"] == ["Get another copy", "Back"]
    assert "Couldn’t start it" in out["says"]


def test_back_leaves_the_swap_going_and_asks_the_server_no_more() -> None:
    out = _run("anotherCopyLeave")
    assert "Getting another copy" in out["under"]
    assert out["stop"] == "stop" and out["asked"] == 0 and out["errors"] == []


def test_the_tv_says_that_a_copy_waits_for_room_until_it_downloads() -> None:
    out = _run("anotherCopyWaits")
    assert "Waiting for space" in out["waiting"] and "Downloading it" not in out["waiting"]
    assert "Downloading it" in out["then"] and "Waiting for space" not in out["then"]


def test_a_tv_with_nobody_chosen_sends_the_person_to_their_phone() -> None:
    out = _run("anotherCopy", "nobody")["offered"]
    assert "on your phone or laptop" in out["says"] and out["buttons"] == ["Back"]


def test_the_tv_says_the_swap_in_the_words_of_the_card_on_a_phone() -> None:
    card = (JS / "watch/another-copy.js").read_text()
    tv = (JS / "tv.js").read_text()
    said = re.findall(r"(?:title|line|note): '([^']+)'", card.split("var ENDS")[1].split("};")[0])
    said += re.findall(r"lineDolby: '([^']+)'", card)
    said += re.findall(r"'([^']+)'", card.split("var STEPS = [")[1].split("]")[0])
    assert len(said) >= 10
    assert [words for words in said if words not in tv] == []


def test_the_tv_says_why_a_swap_was_given_up_on_and_offers_to_try_again() -> None:
    out = _run("anotherCopyGaveUp")
    assert "No copy that came could be used." in out["says"]
    assert out["buttons"] == ["Try again", "Back"]


def test_a_swap_whose_download_a_person_stopped_is_offered_again() -> None:
    assert _run("anotherCopyStopped")["buttons"] == ["Try again", "Back"]
