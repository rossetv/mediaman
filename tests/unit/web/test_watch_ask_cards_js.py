"""The AI's answer on the Watch page: the reason under each card, the group that leads, the
titles shown while the run is still checking them, and how a question with no answer ends. Run
under node against a fake DOM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).parent / "js" / "watch_ask_cards_harness.js"


def _run(scenario: str) -> dict:
    result = subprocess.run(
        ["node", str(HARNESS), scenario],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_because_you_liked_lead_is_bold_and_the_rest_of_the_reason_follows() -> None:
    out = _run("reasons")
    assert out["whys"][0] == {
        "text": "Because you liked Nine Locks · the same dry humour.",
        "bold": ["B:Because you liked Nine Locks"],
        "kids": 1,
    }
    assert out["whys"][2]["bold"] == ["B:Because you watched Orchard"]


def test_the_lead_the_server_names_is_bold_whole_even_where_the_title_has_a_colon() -> None:
    whys = _run("leads")["whys"]
    assert whys[0] == {
        "text": "Because you liked Star Wars: Episode IV · a space saga.",
        "bold": ["B:Because you liked Star Wars: Episode IV"],
        "kids": 1,
    }


def test_a_reason_with_no_lead_or_one_it_does_not_start_with_is_plain_and_whole() -> None:
    whys = _run("leads")["whys"]
    for why, text in zip(
        whys[1:],
        [
            "Because you liked Nine Locks: the same dry humour.",
            "Because you liked Nine Locks: the same dry humour.",
            "A heist done right.",
        ],
        strict=True,
    ):
        assert why == {"text": text, "bold": [], "kids": 0}


def test_a_reason_is_text_never_markup_and_an_empty_one_draws_no_line() -> None:
    out = _run("reasons")
    assert out["imgs"] == 0
    assert out["whys"][1] == {"text": "<img src=x onerror=alert(1)>", "bold": [], "kids": 0}
    assert len(out["whys"]) == 3


def test_the_library_s_picks_lead_the_one_grid() -> None:
    assert _run("leadOwned")["cards"] == ["Film 1", "Film 2"]


def test_the_library_s_picks_lead_whatever_the_server_names_first_and_through_a_narrowing() -> None:
    out = _run("leadHolds")
    assert out["before"] == ["Film 1", "Film 2"]
    assert "Funnier" in out["sent"]
    # A narrowing run's titles so far do not replace the answer it narrows.
    assert out["during"] == ["Film 1", "Film 2"]
    assert out["after"] == ["Film 1", "Film 2"]


def test_a_running_poll_draws_the_titles_checked_so_far_with_outlines_after_them() -> None:
    out = _run("partial")
    assert out["none"] == [[], 10]
    assert out["one"] == [["Film 2"], 9, ["It is funny."]]
    assert out["three"] == [["Film 1", "Film 2", "Film 3"], 7]
    # Done: the outlines go.
    assert out["done"] == [["Film 1", "Film 2", "Film 3"], 0]


THINKING = {
    "kicker": "AI is looking",
    "outlines": 10,
    "busy": "true",
    "off": "",
    "again": "",
    "chip": "Thinking",
}


def _given_up(seen: dict) -> None:
    """The wait is over: no outlines, no "Thinking", one line that says so, and Try again."""
    assert seen["outlines"] == 0
    assert seen["busy"] == "false"
    assert seen["chip"] == "Ask AI"
    assert "couldn’t answer" in seen["off"]
    assert seen["again"] == "Try again"


def test_a_run_that_stays_running_is_given_up_at_the_deadline_and_ended_on_the_server() -> None:
    out = _run("forever")
    assert out["start"] == THINKING
    assert out["before"] == THINKING
    _given_up(out["after"])
    assert out["stopped"] == ["/api/search/assist/runs/7"]
    # Nothing is polled once it is given up.
    assert out["polledAfter"] == 0


def test_the_deadline_counts_the_tries_while_the_run_before_stops_as_well() -> None:
    out = _run("stopping")
    assert out["tries"] == 40
    assert out["before"] == THINKING
    _given_up(out["after"])


def test_a_run_that_fails_or_is_stopped_elsewhere_ends_the_wait_at_once() -> None:
    out = _run("failed")
    _given_up(out["failed"])
    _given_up(out["cancelled"])


def test_try_again_asks_the_question_anew() -> None:
    out = _run("failed")
    assert out["asked"] == ["comedy movies from 2026", "comedy movies from 2026"]
    assert out["again"] == THINKING


def test_the_wait_is_polled_every_half_second() -> None:
    assert _run("slow")["polls"] == 1


def test_the_slow_note_waits_for_a_really_slow_answer() -> None:
    out = _run("slow")
    assert "longer than usual" not in out["at20"]
    assert "longer than usual" in out["at31"]


def test_a_title_changing_redraws_only_the_answer_that_holds_it() -> None:
    out = _run("titleChanged")
    assert out["other"] == 0
    assert out["held"] > 0


def test_the_heading_line_and_chip_row_keep_their_place_while_the_answer_is_looked_for() -> None:
    out = _run("held")
    thinking, answer = out["thinking"], out["answer"]
    # An empty row of the chips' height stands between the heading and the titles ...
    assert thinking["order"] == ["row", "refine", "body"]
    assert thinking["held"] is True
    assert thinking["hiddenFromReaders"] == "true"
    # ... and so does the line that names the question once the AI has put a heading over it.
    assert thinking["askedHeld"] is True
    assert thinking["askedText"] == ""
    # The answer's own chips take that place; nothing is left of the held row.
    assert answer["order"][:2] == ["row", "refine"]
    assert answer["refines"] == 1
    assert answer["held"] is False
    assert answer["askedText"].startswith("\u201ca quiet thriller")


def test_an_outline_has_the_lines_a_card_has_under_its_poster() -> None:
    lines = _run("held")["thinking"]["lines"]
    # A poster, the sub-line, and the why: three lines on a phone, which wider cards trim to two.
    assert lines[0] == "skel skel--poster"
    assert len(lines) == 5
    assert all(line == "skel skel--line" for line in lines[1:])


@pytest.fixture(scope="module")
def named() -> dict:
    return _run("named")


@pytest.mark.parametrize(
    ("case", "first"),
    [
        ("whole", "Glass Orchard"),
        ("subtitled", "Glass Orchard: The Long Frost"),
        ("entered", "Glass Orchard"),
    ],
)
def test_a_name_with_its_year_puts_that_title_first_and_asks_no_ai(
    named: dict, case: str, first: str
) -> None:
    out = named[case]
    assert out["titles"][0] == first
    assert (out["early"], out["own"]) == (0, 0)


def test_a_wish_and_a_year_that_only_begin_a_title_s_words_still_ask(named: dict) -> None:
    assert named["begins"]["asked"] == 1


def test_ask_ai_pressed_on_a_name_with_its_year_still_asks(named: dict) -> None:
    assert named["pressed"]["asked"] == 1


@pytest.mark.parametrize("case", ["wish", "like", "otherYear"])
def test_a_wish_that_holds_a_year_still_goes_to_the_ai(named: dict, case: str) -> None:
    assert named[case]["own"] == 1


def test_a_name_that_ends_in_a_number_is_a_title_and_no_wish(named: dict) -> None:
    assert named["numbered"]["own"] == 0


def test_return_on_a_wish_ending_in_a_year_asks_once_the_search_is_in(named: dict) -> None:
    assert (named["enteredWish"]["early"], named["enteredWish"]["own"]) == (0, 1)
