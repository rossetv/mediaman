"""A disk's own page: what each state of the disk offers, and what each press sends."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_disk_page_harness.js"
G = 1 << 30


def _disk(**over: Any) -> dict[str, Any]:
    disk = {
        "id": 3,
        "name": "Passport",
        "total": 2000 * G,
        "free": 1000 * G,
        "by_kind": {},
        "holds": ["movie", "tv", "anime"],
        "shared": True,
        "can_share": False,
        "can_stop": True,
        "state": "ok",
        "errors": False,
        "emptying": None,
        "away": None,
        "gone": None,
        "speed": None,
        "measured_at": None,
    }
    return {**disk, **over}


def _away(**over: Any) -> dict[str, Any]:
    away = {"since": "2026-12-29T20:46:00+00:00", "can_go": True, "restart": False, "was": "in_use"}
    return _disk(state="away", away={**away, **over})


def _stays(code: str, names: list[str], said: str, titles: int = 0) -> dict[str, Any]:
    return {"code": code, "names": names, "said": said, "titles": titles}


def _run(scenario: str, disk: dict[str, Any], **given: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps({"disk": disk, **given}))


def test_titles_being_left_behind_are_named_and_the_rest_counted() -> None:
    left = [
        _stays("unread", ["Night Ferry"], "can’t be read."),
        _stays("no_room", ["A", "B", "C", "D", "E"], "don’t fit."),
    ]
    emptying = {"moved": 1 * G, "of": 2 * G, "percent": 50, "left": left}
    out = _run("act", _disk(state="emptying", emptying=emptying), press="Keep using it")
    assert "Night Ferry can’t be read." in out["text"]
    assert "A, B, C and 2 more don’t fit." in out["text"]
    assert out["writes"] == [["POST", "/api/disks/3/keep", None]]


@pytest.mark.parametrize(
    ("disk", "offered"),
    [
        (_disk(), ["Stop using it"]),
        (_disk(can_stop=False), []),
        (_disk(state="empty"), ["Use it again", "Done"]),
        (_away(), ["Gone for good"]),
        (_away(can_go=False), []),
        (_away(restart=True), []),
    ],
    ids=["healthy", "the last disk", "empty", "away", "nowhere to go", "needs a restart"],
)
def test_each_state_of_a_disk_offers_only_what_can_be_done(
    disk: dict[str, Any], offered: list[str]
) -> None:
    assert _run("look", disk)["buttons"] == offered


@pytest.mark.parametrize(
    ("for_new", "row"),
    [
        (
            100 * G,
            "20 GB as set for all disks, the rest for new titles."
            " Older titles move to slower disks to make room.Up to 120 GB",
        ),
        (0, "As set for all disks.20 GB"),
    ],
)
def test_a_disks_page_says_what_it_keeps_free_and_why(for_new: int, row: str) -> None:
    reading = {"id": 3, "total_bytes": 2000 * G, "free_bytes": 120 * G, "available_bytes": 900 * G}
    reading |= {"kinds": {}, "keep_free_bytes": 20 * G, "for_new_bytes": for_new}

    out = _run("look", _disk(), beside=[_disk(id=4, name="Media")], readings=[reading])

    assert f"Keeps free{row}" in out["text"]


@pytest.mark.parametrize("readings", [[], [{"id": 3, "readable": False}]], ids=["none", "failed"])
def test_a_disk_with_no_reading_says_nothing_of_what_it_keeps_free(
    readings: list[dict[str, Any]],
) -> None:
    out = _run("look", _disk(), beside=[_disk(id=4, name="Media")], readings=readings)

    assert "Speed" in out["text"] and "Keeps free" not in out["text"]


def test_a_disk_counted_as_gone_is_taken_off_the_list() -> None:
    gone = {"at": "2026-12-19T10:00:00+00:00", "restart": False}
    out = _run("act", _disk(state="gone", gone=gone), press="Take it off")
    assert out["writes"] == [["DELETE", "/api/disks/3", None]]
    assert out["toSpace"] == 1 and out["went"] == []


@pytest.mark.parametrize("state", ["empty", "emptying"])
def test_done_goes_to_disk_space_as_the_way_back_has_it(state: str) -> None:
    emptying = _MOVED if state == "emptying" else None
    out = _run("act", _disk(state=state, emptying=emptying), press="Done")
    assert out["toSpace"] == 1 and out["went"] == []


@pytest.mark.parametrize(
    ("over", "offered"),
    [
        ({"asked": True, "answer": None}, ["Coming back", "Gone for good"]),
        ({"asked": False, "answer": None}, ["Gone for good"]),
        ({"asked": True, "answer": "coming"}, ["Gone for good"]),
    ],
    ids=["the question is open", "not asked yet", "answered"],
)
def test_an_away_disk_offers_both_answers_while_the_question_is_open(over, offered) -> None:
    assert _run("look", _away(**over))["buttons"] == offered


@pytest.mark.parametrize("press", ["Coming back", "Gone for good"])
def test_an_answer_the_keyboard_is_on_keeps_the_focus_when_the_page_redraws(press: str) -> None:
    assert _run("focused", _away(asked=True, answer=None), press=press) is True


def test_a_new_name_is_saved_and_a_taken_one_is_said() -> None:
    taken = {"PUT /api/disks/3": {"fail": 409, "error": "name_taken"}}
    out = _run("rename", _disk(), name="Media", routes=taken)
    assert "Save" not in out["before"]["buttons"]
    assert out["writes"] == [["PUT", "/api/disks/3", {"name": "Media"}]]
    assert "Another disk has that name." in out["text"]


def test_a_refused_press_says_what_the_server_said() -> None:
    silent = {"fail": 409, "error": "plex_silent", "said": "Plex isn’t answering."}
    routes = {"POST /api/disks/3/keep": silent}
    emptying = {"moved": 0, "of": G, "percent": 0, "left": []}
    disk = _disk(state="emptying", emptying=emptying)
    out = _run("act", disk, press="Keep using it", routes=routes)
    assert "Plex isn’t answering." in out["text"]


def test_a_disk_that_holds_one_library_is_offered_for_all_of_them() -> None:
    disk = _disk(shared=False, can_share=True, holds=["movie"])
    out = _run("act", disk, press="Use it for everything")
    assert "It holds only films now." in out["text"]
    assert out["shared"] == [3]


def test_a_reading_that_comes_while_the_name_is_typed_leaves_the_caret_where_it_is() -> None:
    out = _run("typing", _disk(), name="Passport two", at=8)
    assert out == {"value": "Passport two", "caret": [8, 8], "same": False}


def test_once_all_that_can_move_has_the_disk_can_be_unplugged_and_what_stays_is_named() -> None:
    left = [
        _stays("target_exists", ["Night Ferry", "films/b/poster.jpg"], "couldn’t be moved.", 1),
        _stays("unknown", ["films/a.mkv"], "isn’t in mediaman."),
    ]
    emptying = {"moved": G, "of": 2 * G, "percent": 50, "left": left, "rest_moved": True}
    out = _run("look", _disk(state="emptying", emptying=emptying))
    assert "You can unplug Passport now" in out["text"]
    for words in ("films/b/poster.jpg couldn’t be moved.", "films/a.mkv isn’t in mediaman."):
        assert words in out["text"]
    assert "“Gone for good” then lets people get that title again." in out["text"]
    assert "It is empty" not in out["text"] and "You get a message" not in out["text"]
    assert out["buttons"] == ["Keep using it", "Done"]


@pytest.mark.parametrize(
    ("readings", "failed"),
    [([], False), ([{"id": 3, "readable": False}], True)],
    ids=["none made yet", "a reading failed"],
)
def test_a_disk_with_no_total_known_gets_no_made_up_figure(
    readings: list[dict[str, Any]], failed: bool
) -> None:
    out = _run("look", _disk(total=0, free=0), readings=readings)
    assert "available of" not in out["text"]
    assert ("Can’t be read right now" in out["text"]) is failed


_MOVED = {"moved": G, "of": 2 * G, "percent": 50, "left": [], "rest_moved": True}


@pytest.mark.parametrize(
    ("over", "title", "offered"),
    [
        ({}, "Passport", ["Stop using it"]),
        (
            {"state": "emptying", "emptying": {**_MOVED, "rest_moved": False}},
            "Moving its titles to the other disks",
            ["Keep using it"],
        ),
        (
            {"state": "emptying", "emptying": _MOVED},
            "You can unplug Passport now",
            ["Keep using it", "Done"],
        ),
        ({"state": "empty"}, "You can unplug Passport now", ["Use it again", "Done"]),
    ],
    ids=["in use", "emptying", "the rest has moved", "empty"],
)
def test_a_disk_giving_errors_says_so_and_offers_what_its_state_does(over, title, offered) -> None:
    out = _run("look", _disk(errors=True, **over))
    assert "Giving errors, so no new titles go there" in out["text"]
    assert title in out["text"] and out["buttons"] == offered


@pytest.mark.parametrize(
    ("state", "emptying", "said"),
    [
        ("emptying", _MOVED, "mediaman goes on emptying it once it is back."),
        ("empty", None, "It is empty, and leaves the list by itself."),
    ],
    ids=["being emptied", "empty"],
)
def test_a_disk_that_is_away_still_says_that_it_was_being_emptied(state, emptying, said) -> None:
    out = _run("look", {**_away(can_go=False, was=state), "emptying": emptying})
    assert "Away since" in out["text"] and said in out["text"]


@pytest.mark.parametrize("replaced", [False, True])
def test_a_disk_that_is_away_says_that_another_is_in_its_place(replaced: bool) -> None:
    out = _run("look", _away(replaced=replaced))
    line = "Another disk is mounted in its place, and can be added once this one is gone for good."
    assert (line in out["text"]) is replaced
    assert out["buttons"] == ["Gone for good"]


_MEASURED = {"speed": 690_000_000, "measured_at": "2020-12-10T12:00:00"}
_ON = "Last measured on 10 December."
_LATER = "Titles untouched longest move here from faster disks."


@pytest.mark.parametrize(
    ("over", "tiers", "row"),
    [
        (_MEASURED, [[3], [4]], f"{_ON} New titles go here first.Fast, 690 MB/s"),
        (_MEASURED, [[4], [3]], f"{_ON} {_LATER}Fast, 690 MB/s"),
        (_MEASURED, [[3, 4]], f"{_ON}Fast, 690 MB/s"),
        ({}, [[4], [3]], "Until it is measured, it counts as the slowest.Not measured yet"),
        (
            {**_MEASURED, "state": "away", "away": _away()["away"]},
            [[4], [5]],
            f"{_ON}Fast, 690 MB/s",
        ),
    ],
    ids=["first", "later", "nothing faster or slower", "not measured", "away"],
)
def test_the_speed_row_says_when_it_was_measured_and_where_the_disk_stands(
    over: dict[str, Any], tiers: list[list[int]], row: str
) -> None:
    assert f"Speed{row}" in _run("look", _disk(**over), tiers=tiers)["text"]


def test_the_disks_place_is_said_anew_when_only_the_other_disks_changed() -> None:
    out = _run("retiered", _disk(**_MEASURED), tiers=[[3], [4]], then=[[4], [3]])
    assert _LATER in out["text"]


def test_a_disk_behind_a_kept_one_is_not_said_to_take_new_titles_first() -> None:
    out = _run("look", _disk(**_MEASURED), tiers=[[3], [4]], kept_first=True)
    assert f"Speed{_ON}Fast, 690 MB/s" in out["text"]


def test_today_is_no_longer_said_of_yesterdays_measurement() -> None:
    before, after = _run(
        "overnight",
        _disk(**_MEASURED),
        now="2020-12-10T18:00:00",
        later="2020-12-11T00:01:00",
    )
    assert "Last measured today at 12:00." in before
    assert "Last measured yesterday at 12:00." in after


def test_a_name_that_differs_only_by_spaces_is_not_left_to_be_saved() -> None:
    out = _run("rename", _disk(), name="Passport ")
    assert "Save" not in out["buttons"]
    assert out["writes"] == []


@pytest.mark.parametrize("silent", [False, True])
def test_an_emptying_that_waits_for_plex_says_so(silent: bool) -> None:
    emptying = {"moved": 0, "of": G, "percent": 0, "left": [], "silent": silent}
    out = _run("look", _disk(state="emptying", emptying=emptying))
    line = "Plex isn’t answering, so nothing moves just now. It goes on by itself."
    assert (line in out["text"]) is silent


@pytest.mark.parametrize(
    ("over", "said"),
    [
        ({"answer": "coming"}, True),
        ({"answer": None}, False),
        ({"answer": "coming", "was": "empty"}, False),
        ({"answer": "coming", "replaced": True}, False),
    ],
    ids=["answered", "not answered", "nothing on it", "another in its place"],
)
def test_a_disk_said_to_be_coming_back_is_told_as_waited_for(over, said: bool) -> None:
    out = _run("look", _away(**over))
    assert ("You said it is coming back, so mediaman waits." in out["text"]) is said
