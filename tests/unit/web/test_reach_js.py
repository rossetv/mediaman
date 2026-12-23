"""When a page says that mediaman does not answer, and what its requests do meanwhile
(core/reach.js and core/api.js), run under node with a clock that is stepped."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

HARNESS = Path(__file__).with_name("js") / "reach_harness.js"


@pytest.fixture(scope="module")
def out() -> dict:
    result = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_restart_is_silent_and_a_read_is_answered_as_soon_as_it_is_over(out) -> None:
    assert out["restart"] == {
        "during": {"read": "waits", "asked": 1},
        "read": "came",
        "soon": True,
        "asked": 2,
        "said": [],
    }
    assert out["slowRestart"] == []


def test_a_long_silence_is_said_and_ends_by_itself(out) -> None:
    lost = out["lost"]
    assert lost["before"] == {"said": 0, "read": "waits"}
    assert lost["lost"]["said"] == "Can’t reach mediaman"
    assert lost["lost"]["read"]["error"] == "network_error"
    assert lost["lost"]["poll"] == "waits"
    # Every 3 s for five minutes, so a page is soon right again, and every 10 s after that.
    assert 55 <= lost["early"] <= 85
    assert 8 <= lost["slower"] <= 14
    assert (lost["poll"], lost["after"], lost["last"]) == ("came", False, "")


def test_time_asleep_or_hidden_does_not_count(out) -> None:
    assert out["night"] == {"woken": 0, "later": True}
    assert out["shownAgain"] == {"hidden": 0, "said": []}


def test_a_read_that_hangs_is_let_go_and_asked_again(out) -> None:
    assert out["hung"] == {"held": 1, "asked": 2, "read": "came"}


def test_a_read_that_runs_out_of_time_is_asked_once_more_and_no_longer(out) -> None:
    late = out["late"]
    assert late.pop("/a") == [2, 2, "failed"]
    # These take the server longer, so one is still being waited for after 40 s.
    assert list(late.values()) == [[1, 2, "failed"]] * 3


def test_held_writes_all_go_as_mediaman_returns_and_none_waits_for_another_address(out) -> None:
    got = out["heldWritesGoAtOnce"]
    assert sorted(got["back"]) == ["/one", "/two"]
    assert got["after"][2:] == ["/three"]


def test_held_writes_to_one_address_go_one_after_another_and_wait_only_so_long(out) -> None:
    assert out["heldWritesToOneAddress"] == {"early": 1, "then": 2, "ends": ["waits", "waits"]}


def test_a_held_write_is_refused_at_once_when_given_up_or_when_mediaman_is_lost(out) -> None:
    assert out["heldWritesGivenUp"] == {
        "aborted": "AbortError",
        "lost": ["failed", "failed"],
        "sent": 0,
    }


def test_a_press_held_through_a_nights_sleep_is_not_sent(out) -> None:
    assert out["heldOverANight"] == {
        "gone": 0,
        "sent": 0,
        "said": "That wasn’t sent. Try again.",
    }


def test_writes_waiting_their_turn_are_sent_as_the_page_goes(out) -> None:
    assert out["queuedWritesAsThePageGoes"] == {"before": 1, "gone": 3, "kept": 2, "after": 3}


def test_a_held_write_is_sent_once_as_the_page_goes_though_the_silence_lasts(out) -> None:
    # before the page goes, sent by its going, sent to outlive it, sent in all
    assert out["heldWritesAsThePageGoesInASilence"] == {"one": [0, 1, 1, 1], "behind": [1, 1, 1, 1]}


def test_a_held_write_is_refused_after_two_minutes_though_nothing_happens(out) -> None:
    got = out["heldWriteInAHiddenTab"]
    assert got["then"] == {"is": "failed", "said": "That wasn’t sent. Try again."}
    assert got["sent"] == 0


def test_a_change_still_held_as_the_page_goes_is_sent_then_and_only_then(out) -> None:
    assert out["heldChangeAsThePageGoes"] == {"before": 0, "gone": 1, "kept": ["/w"], "after": 1}


def test_a_change_still_held_as_the_tab_hides_waits_for_mediaman(out) -> None:
    assert out["heldChangeAsTheTabHides"] == {"hidden": 0, "after": 1}


def test_short_silences_do_not_start_a_slow_read_again_and_again(out) -> None:
    assert out["gapsOverASlowRead"] == {"young": [1, "came"], "old": [2, "came"]}


def test_an_older_read_that_still_hangs_is_asked_anew_once_mediaman_is_back(out) -> None:
    got = out["hungOverARestart"]
    assert (got["old"], got["write"]) == ("came", "waits")
    assert got["sent"] == ["/a", "/a", "/b", "/b", "/w"]


def test_a_read_only_it_gets_no_answer_to_fails_and_mediaman_is_not_called_away(out) -> None:
    assert out["neverAnswered"] == {"read": "failed", "said": []}


def test_a_write_whose_answer_was_lost_is_not_sent_again_and_says_it_is_not_known(out) -> None:
    for how in ("cut", "away"):
        got = out["writeCut"][how]
        assert (got["write"]["error"], got["doubt"], got["sent"]) == ("network_error", True, 1)


def test_a_write_pressed_in_the_gap_is_sent_once_after_it(out) -> None:
    got = out["writeInTheGap"]
    # Where a play is now would be wrong later, so it is not kept.
    assert got["during"] == {
        "write": "waits",
        "moment": "network_error",
        "sent": ["/api/watch/progress"],
    }
    assert (got["write"], got["sent"]) == ("came", ["/api/watch/progress", "/w"])


def test_a_write_pressed_while_mediaman_is_lost_is_refused_unsent(out) -> None:
    got = out["writeWhileLost"]
    assert got["sent"] == 0
    assert got["write"]["message"] == "Can’t reach mediaman. Nothing was sent."


def test_an_answer_of_mediamans_own_is_never_called_silence(out) -> None:
    assert out["ownAnswers"] == {
        str(status): ["failed", status, 1, False] for status in (401, 404, 500, 503)
    }


def test_offline_is_said_once_a_request_has_failed_and_goes_as_the_network_is_back(out) -> None:
    assert out["offline"] == {
        "unasked": 0,
        "blip": 0,
        "said": "You’re offline",
        "poll": "came",
        "last": "",
    }


def test_a_read_its_caller_gives_up_is_not_made_later(out) -> None:
    assert out["givenUp"] == {"read": "AbortError", "asked": 1}


def test_a_poll_that_comes_due_again_joins_the_read_that_waits(out) -> None:
    assert out["polls"] == 1
