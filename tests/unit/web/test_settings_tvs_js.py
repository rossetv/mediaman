"""The TVs & Casting section lists the paired TVs, and asks before it unpairs one.

The real script runs under node against a small fake DOM.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from tests.unit.web._css import px, style

HARNESS = Path(__file__).parent / "js" / "settings_tvs_harness.js"
PANELS = "_settings_pg_panels.css"


def _run(scenario: str):
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_each_tv_reads_as_its_name_alone_with_no_sentence_of_who_or_when() -> None:
    got = _run("list")
    assert [row["text"] for row in got["rows"]] == ["Living room", "Den"]
    assert got["asked"] == ["GET /api/tvs/all"]


def test_whether_a_tv_is_on_is_a_dot_named_for_those_who_cannot_see_it() -> None:
    dots = [row["dot"] for row in _run("list")["rows"]]
    assert dots == [
        ["conn-dot ok", "img", "On now", "On now"],
        ["conn-dot off", "img", "Off, not seen yet", "Off, not seen yet"],
    ]


def test_rename_and_unpair_are_icons_named_by_tooltip_and_for_each_tv() -> None:
    rows = _run("list")["rows"]
    assert rows[0]["buttons"] == [
        ["", "Rename", "Rename Living room", "i-pencil"],
        ["", "Unpair", "Unpair Living room", "i-link-slash"],
    ]
    assert rows[1]["buttons"][1][2] == "Unpair Den"


def test_who_a_tv_is_paired_with_shows_as_chips_and_a_lone_one_has_no_unpair_of_its_own() -> None:
    rows = _run("list")["rows"]
    assert [row["chips"] for row in rows] == [
        [["maren", True], ["tobias", True]],
        [["tobias", False]],
    ]


def test_no_tvs_says_so_and_nothing_more() -> None:
    said = _run("empty")
    assert said.strip() == "No TVs yet"
    assert "older" not in said.lower()


def test_a_list_that_did_not_load_can_be_tried_again() -> None:
    got = _run("unloaded")
    assert "Couldn’t load" in got["before"]
    assert got["look"] == ["fld-sub is-err", "setg-retry"]
    assert got["after"] == 1


def test_a_tv_is_unpaired_only_after_a_question_and_at_its_own_address() -> None:
    got = _run("forget")
    assert (got["asked"], got["kept"]) == (False, 2)
    assert got["deleted"] == ["/api/tvs/2", "/api/tvs/1"]
    assert "No TVs yet" in got["left"]
    assert got["dropped"] == [2, 1]


def test_cancel_comes_first_in_each_panel_and_the_question_starts_on_it() -> None:
    got = _run("order")
    assert got["sure"] == [["Cancel", "Unpair this TV"], True]
    assert got["rename"][-2:] == ["Cancel", "Save"]


def test_a_tv_is_unpaired_in_the_same_word_profile_and_the_tv_use() -> None:
    got = _run("order")
    assert "Unpair" in got["row"]
    said = " ".join(got["words"])
    assert "Unpair Living room?" in said
    assert "Couldn’t unpair it." in said
    assert "forget" not in said.lower()
    assert "To use it again, pair it with a new code." in got["again"]


def test_a_rename_that_failed_keeps_what_was_typed() -> None:
    assert _run("rename") == {"failed": True, "name": "Den"}


def test_the_save_bar_saves_the_chromecast_switch_and_minds_no_tv_name_being_typed() -> None:
    got = _run("saved")
    assert (got["afterName"], got["afterEdit"]) == (False, True)
    assert got["sent"] == [{"google_cast_enabled": "true"}]


def test_cancel_fades_the_question_out_before_it_goes() -> None:
    got = _run("leaving")
    assert got["question"] == [True, "tv-sure is-leaving", True]
    assert got["gone"] is False
    assert got["reduced"] is True


def test_an_admin_unpairs_one_of_the_people_a_tv_is_paired_with() -> None:
    out = _run("people")
    assert out["deleted"] == ["/api/tvs/1/people/tobias"]
    assert [chip[0] for chip in out["left"]] == ["maren"]


def test_the_one_person_left_keeps_their_chip_but_not_its_unpair() -> None:
    assert _run("people")["left"] == [["maren", False]]


def test_each_person_of_a_tv_is_shown_by_their_picture_over_their_letter() -> None:
    assert _run("faces") == [["M", "/api/avatars/3?v=ab", True], ["T", None, None]]


def test_an_off_tv_says_when_it_was_last_seen_in_words_and_an_on_one_shows_only_its_dot() -> None:
    assert _run("seen") == [None, ["seen 3 days ago", "true"], None]


def test_a_tv_last_seen_long_ago_keeps_its_day_and_month_on_one_line() -> None:
    assert _run("seenLongAgo") == "seen 29\u00a0Jan"


def test_a_persons_chip_is_as_roomy_after_its_name_as_after_its_unpair() -> None:
    plain = style(".setg-pg .tv-ppl li", PANELS)
    with_x = style(".setg-pg .tv-ppl li:has(.tv-ppl__x)", PANELS)
    # The unpair is a circle like the picture, so it sits as far in from the edge as the picture.
    assert px(with_x["padding-right"]) == px(plain["padding"].split()[3])
    # A name alone stands clear of the round end.
    assert px(plain["padding"].split()[1]) >= 8


def test_the_tv_list_is_fetched_once_on_the_first_open_and_not_when_the_script_starts() -> None:
    assert _run("firstOpen") == {"started": 0, "opened": ["GET /api/tvs/all"]}


def test_the_tv_list_is_read_again_each_time_the_section_is_opened() -> None:
    out = _run("reread")
    assert out == {
        "first": ["Living room"],
        "elsewhere": ["Living room"],
        "opened": ["Living room", "Den"],
    }
