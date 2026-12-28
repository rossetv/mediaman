"""profile-claude.js run under node against a fake DOM: the ten minutes for connecting a Claude."""

from __future__ import annotations

from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "profile_claude_harness.js"
DEFAULT_LINE = "Connect ClaudeAsk Claude to find and play things here"


def _run(scenario: str) -> dict:
    return run_harness(HARNESS, scenario, timeout=60)


def test_pressing_the_row_starts_the_ten_minutes_and_opens_the_countdown() -> None:
    out = _run("pressStarts")
    assert out["sent"] == ["POST"]
    assert out["asked"] == ["connect Claude"]
    assert out["went"] == ["profile/claude"]
    assert out["view"]["left"] == "10:00"
    assert out["view"]["address"] == "https://films.example.com/mcp"
    assert out["said"] == ["Ten minutes left"]
    assert out["line"] == "Connect ClaudeOpen for 10 more minutes"


def test_a_confirmation_given_up_starts_nothing_and_stays_in_profile() -> None:
    out = _run("givenUp")
    assert out == {"sent": [], "went": [], "toasts": [], "line": DEFAULT_LINE}


def test_a_link_to_the_row_scrolls_to_it_once_and_presses_nothing() -> None:
    out = _run("linkedToRow")
    assert out["scrolled"] == ["linked"]
    for way in ("linked", "plain"):
        assert out[way] == {"sent": [], "focused": False}, way


def test_the_views_address_alone_never_starts_the_ten_minutes() -> None:
    out = _run("byAddress")
    for way in ("reload", "link"):
        assert out[way] == {"sent": [], "asked": [], "went": ["profile (in its place)"]}, way
    assert out["back"] == {"posts": 1, "went": ["profile (in its place)"]}
    assert out["running"]["sent"] == [] and out["running"]["went"] == []
    assert out["running"]["view"]["left"] == "10:00"


def test_the_time_left_is_counted_from_the_servers_end_and_clock() -> None:
    out = _run("counting")
    assert out["slept"] == "7:59"
    assert out["line"] == "Connect ClaudeOpen for 8 more minutes"
    # A second press goes back to the same countdown.
    assert out["again"] == {"sent": ["POST"], "went": "profile/claude", "left": "7:59"}
    assert out["last"] == "0:01"
    assert out["said"] == ["Ten minutes left", "One minute left"]


def test_at_nought_the_view_says_it_is_over_and_offers_another_go() -> None:
    out = _run("over")
    over = out["over"]
    assert (over["left"], over["over"], over["steps"], over["button"]) == (
        "0:00",
        True,
        False,
        "Start again",
    )
    assert over["head"] == "The ten minutes are over"
    assert out["sent"] == ["POST", "POST"]
    assert out["asked"] == ["connect Claude", "connect Claude"]
    assert (out["again"]["over"], out["again"]["button"]) == (False, "Stop")


def test_stop_ends_the_time_and_goes_back_to_profile() -> None:
    out = _run("stop")
    assert out["sent"] == ["POST", "DELETE"]
    assert out["went"] == ["profile/claude", "back"]
    assert out["toasts"] == ["Stopped. Nothing was connected."]
    assert out["line"] == DEFAULT_LINE


def test_stop_after_claude_connected_says_it_is_connected() -> None:
    out = _run("stopAfterConnected")
    assert out["sent"] == ["POST", "DELETE"]
    assert out["went"] == ["profile/claude", "back"]
    assert out["toasts"] == ["Claude is connected"]


def test_a_connection_made_ends_the_countdown_once() -> None:
    out = _run("connected")
    assert out["waiting"]["went"] == ["profile/claude"]
    assert out["waiting"]["view"]["over"] is False
    assert out["went"] == ["profile/claude", "back"]
    assert out["toasts"] == ["Claude is connected"]


def test_a_time_stopped_from_elsewhere_goes_back_to_profile_without_saying_connected() -> None:
    out = _run("stoppedElsewhere")
    assert out == {"went": ["profile/claude", "back"], "toasts": []}


def test_without_a_web_address_the_row_starts_nothing_and_says_what_is_needed() -> None:
    out = _run("noAddress")
    admin, viewer = out["admin"], out["viewer"]
    for row in (admin, viewer):
        assert (row["tag"], row["sent"], row["asked"], row["went"]) == ("DIV", [], [], [])
    assert "mediaman needs a web address first." in admin["line"]
    assert admin["link"] == "/?you=settings/connections"
    assert "Ask an admin to give mediaman its web address." in viewer["line"]
    assert viewer["link"] is None
