"""pair.js run under node against a fake DOM: the code a TV shows, and the TV's name."""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HINT = "You already have a TV with this name. You can still use it."
HARNESS = Path(__file__).parent / "js" / "pair_harness.js"


_run = partial(run_harness, HARNESS, timeout=60)


@pytest.fixture(scope="module")
def refused() -> dict:
    return _run("numberRefused")


def test_a_code_from_a_qr_code_pairs_nothing_until_the_person_agrees() -> None:
    out = _run("fromQr")
    assert out["before"] == {
        "sent": 0,
        "boxes": "482916",
        "agree": True,
        "readOnly": True,
        # the code stays in no address
        "replaced": ["/pair"],
    }
    assert out["sent"][0] == ["/api/tvs/pair", {"code": "482916"}]


def test_the_tv_is_named_after_it_is_paired() -> None:
    out = _run("fromQr")
    assert out["named"] == {
        "shown": ["pair-name-form"],
        "name": "Living room",
        "pills": ["true", "false"],
    }
    # sent once, however often it is pressed
    assert out["sent"][1:] == [["/api/tvs/7", {"name": "Bedroom TV"}]]
    assert (out["shown"], out["says"]) == (["pair-done"], "Bedroom TV is ready")
    assert out["focused"] == "pair-ready"


def test_six_numbers_are_sent_as_they_are_typed_and_a_refusal_says_why() -> None:
    out = _run("typed")
    assert out["early"] == 0
    wrong, tries, tvs, away = out["out"]
    assert wrong[0] == "482916"
    assert wrong[1][0] == "pair__why bad" and "isn’t right" in wrong[1][1] and wrong[2] == ""
    assert "five minutes" in tries[1][1]
    assert "Unpair one" in tvs[1][1]
    # what was not answered is sent again at a press
    assert (away[1], away[2]) == (["pair__why bad", "Away"], "333333")
    # a failed send keeps the typed view, and the button stays so a number pad with no Go key can resend
    assert out["view"] == {"readOnly": False, "ask": False, "agree": True, "steps": True}
    assert out["last"][1]["code"] == "333333" and out["shown"] == ["pair-name-form"]


def test_pressing_pair_with_a_short_code_says_six_numbers_are_needed_and_sends_nothing() -> None:
    out = _run("shortPress")
    assert out["sent"] == 1
    assert out["says"][0] == "pair__why bad" and "six numbers" in out["says"][1]
    assert (out["focused"], out["agree"]) == ("pair-code", True)


def test_a_tv_others_are_paired_with_is_joined_under_their_name_without_a_question() -> None:
    out = _run("joined")
    assert (out["asked"], out["sent"]) == ([], [{"code": "482916"}])
    assert (out["shown"], out["says"]) == (["pair-done"], "Living room is ready")
    assert (out["people"], out["listed"]) == (["amy", "bob"], True)


def test_each_person_paired_with_the_tv_is_shown_by_their_picture_over_their_letter() -> None:
    out = _run("joined")
    # The letter stays under the picture, for where it fails to load, and alone where there is none.
    assert out["faces"] == [["A", "/api/avatars/2?v=ab", True], ["B", None, None]]


def test_a_tv_paired_again_keeps_its_name_and_another_code_can_be_scanned() -> None:
    out = _run("again")
    assert out["name"] == "Den"
    assert out["empty"] == [1, "Give it a name."]
    assert out["failed"] == [["pair-name-form"], "Away"]
    assert out["scanned"] == [["pair-form"], "111222", 2]


def test_a_new_tv_is_named_with_the_first_free_name_and_a_repeat_is_flagged() -> None:
    out = _run("twoTvs")
    assert out["shown"] == ["pair-name-form"]
    assert out["first"] == ["Living room 3", ""]
    assert out["same"][0] == "pair__why" and "already have" in out["same"][1]
    assert out["folded"] != ""
    assert out["fresh"] == ""


def test_the_name_is_still_offered_when_the_tvs_cannot_be_listed() -> None:
    out = _run("noList")
    assert (out["name"], out["shown"]) == ("Living room", ["pair-name-form"])


def test_the_name_form_shows_at_once_and_a_late_list_never_overrides_typing() -> None:
    out = _run("lateList")
    assert out["before"] == [["pair-name-form"], "Living room"]
    assert out["after"] == "Living room 2"
    assert out["typed"][0] == "Living room" and "already have" in out["typed"][1]


def test_a_list_arriving_during_a_save_leaves_the_field_as_sent() -> None:
    out = _run("listDuringSave")
    assert out["sent"] == ["/api/tvs/7", {"name": "Living room"}]
    assert out["name"] == "Living room"
    assert out["says"] == "Away"


def test_a_list_from_the_first_pairing_does_not_touch_the_second() -> None:
    out = _run("secondPairing")
    assert out == {"shown": ["pair-name-form"], "name": "Living room"}


def test_a_repeat_is_said_once_and_spaces_do_not_hide_it() -> None:
    out = _run("rewrite")
    assert out["writes"] == [HINT]
    assert out["spaced"] == HINT


def test_the_hint_keeps_two_lines_of_room_and_the_chosen_pill_shows_in_forced_colours() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_pair.css").read_text()
    assert re.search(
        r"#pair-name-why \{ min-height: (36px|calc\(36rem / 17\)); line-height: (18px|calc\(18rem / 17\));",
        css,
    )
    forced = css.split("@media (forced-colors: active)")[-1]
    assert "background: Highlight" in forced and "color: HighlightText" in forced


def test_a_second_press_of_save_tells_the_person_again() -> None:
    out = _run("repeatedErrors")
    assert out["failed"] == ["", "Away", "", "Away"]
    assert out["empty"] == ["", "Give it a name.", "", "Give it a name."]


def test_a_late_error_is_not_written_over_what_was_typed_or_a_save_that_went_through() -> None:
    out = _run("lateError")
    assert out["typed"] == ""
    assert out["saved"] == [["pair-done"], ""]


def test_a_malformed_list_leaves_the_name_form_as_it_was() -> None:
    out = _run("badList")
    assert out == [[["pair-name-form"], "Living room"]] * 4


def test_a_list_arriving_after_a_rescan_changes_nothing() -> None:
    out = _run("rescan")
    assert out == {"shown": ["pair-form"], "name": "Living room"}


def test_each_step_of_pairing_comes_in_and_at_once_under_reduced_motion() -> None:
    css = (HARNESS.parents[4] / "src/mediaman/web/static/css/_pair.css").read_text()
    step = r"\.pair form, #pair-done, #pair-stopped \{ animation: ([^;]+);"
    moves = re.findall(step, css)
    assert "var(--dur)" in moves[0] and moves[1] == "none"
    assert "prefers-reduced-motion" in css[: css.rindex("animation: none")]


def test_a_link_opens_on_the_number_which_is_sent_only_once_the_server_has_answered() -> None:
    out = _run("slowLink")
    assert out["before"] == [["pair-match-form"], "true", "true"]
    # the digits typed meanwhile stay, and the code runs out from the answer on
    assert (out["early"], out["go"], out["left"], out["waits"]) == (0, "false", "47", [240000])
    assert out["opened"] == ["482916"]


def test_a_tv_is_paired_only_with_both_digits_and_a_press() -> None:
    out = _run("link")
    assert out["step"] == {
        "shown": ["pair-match-form"],
        "focused": "pair-match",
        "go": "true",
        "says": "You have one try.",
        "waits": [240000],
    }
    assert out["one"] == ["4", "true", 0]
    # digits only, two at most, and the second one sends nothing
    assert out["two"] == ["47", "false", 0]
    # while it is sent neither button acts, and the answer decides, not the clock
    assert out["sending"] == ["Pairing…", "true", ["pair-match-form"], 1]
    assert out["sent"][0] == ["/api/tvs/pair", {"code": "482916", "match": "47"}]
    assert (out["shown"], out["left"]) == (["pair-name-form"], "")


def test_a_typed_code_opens_the_number_step_and_it_closes_as_the_code_runs_out() -> None:
    out = _run("typedNumber")
    assert out["step"] == [["pair-match-form"], "pair-match", [90000], 0]
    assert (out["shown"], out["bad"], out["boxes"], out["left"]) == (["pair-form"], True, "", "")
    assert out["says"][0] == "pair__why bad" and out["says"][1].startswith("The code ran out")
    assert out["focused"] == "pair-code"


@pytest.mark.parametrize(
    ("error", "words"),
    [
        ("wrong_match", "That wasn’t the number"),
        ("wrong_code", "The code ran out"),
        ("too_many_tries", "Wait five minutes"),
        ("too_many_tvs", "Unpair one"),
        ("network_error", "Something went wrong. Try again."),
    ],
)
def test_a_refused_number_goes_back_to_typing_a_code_and_says_why(
    refused: dict, error: str, words: str
) -> None:
    out = refused[error]
    assert (out["shown"], out["bad"], out["left"], out["waits"]) == (["pair-form"], True, "", [])
    assert words in out["says"][1]


def test_i_didnt_start_this_ends_the_code_and_says_so_without_waiting() -> None:
    out = _run("stop")
    assert out["sent"] == [["/api/tvs/pair/stop", {"code": "482916"}]]
    assert (out["shown"], out["focused"]) == (["pair-stopped"], "pair-stopped-ok")
    assert (out["left"], out["waits"]) == ("", [])


def test_a_link_the_server_does_not_answer_about_can_still_be_pressed() -> None:
    out = _run("openUnanswered")
    assert out["after"] == {
        "shown": ["pair-form"],
        "boxes": "482916",
        "off": None,
        "agree": True,
        "says": ["pair__why bad", "Something went wrong. Try again."],
    }
    assert out["sent"] == [["/api/tvs/pair", {"code": "482916"}]]


def test_a_link_the_server_refuses_says_why() -> None:
    wrong, tries, tvs = _run("openRefused")
    for out, words in ((wrong, "isn’t right"), (tries, "five minutes"), (tvs, "Unpair one")):
        assert out[0] == ["pair-form"] and out[1] is True and words in out[2] and out[3] == ""


def test_a_link_opened_again_starts_over_from_any_step() -> None:
    step, stopped, late = _run("linkedAgain")
    for out in (step, stopped):
        assert (out["shown"], out["boxes"], out["waits"], out["left"]) == (
            ["pair-form"],
            "111222",
            [],
            "",
        )
        assert out["opened"] == ["482916", "111222"]
    # an answer about the earlier link changes nothing
    assert late == {"shown": ["pair-form"], "boxes": "111222"}


def test_a_password_to_change_first_sends_the_person_to_change_it() -> None:
    assert _run("sentAway") == {"code": "/force-password-change", "name": "/force-password-change"}
