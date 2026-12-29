"""The panel's TVs page: each TV as a screen, renaming and unpairing it, and the Chromecast switch.

The real scripts run under node against a small fake DOM.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "panel_tvs_harness.js"
TEMPLATE = Path(__file__).resolve().parents[3] / "src/mediaman/web/templates/panes/_p_tvs.html"


def _run(scenario: str, **args: Any) -> Any:
    return run_harness(HARNESS, scenario, json.dumps(args))


def test_each_tv_says_whether_it_is_playing_or_when_it_was_seen_and_who_it_is_paired_for() -> None:
    out = _run("wall")
    assert [(c["name"], c["status"]) for c in out["cards"]] == [
        ("Living room", "Playing"),
        ("Bedroom", "Seen yesterday"),
        ("Den", "On, nothing playing"),
        ("Attic", "Seen 29 January"),
        ("Shed", "Not seen yet"),
    ]
    assert [c["who"] for c in out["cards"][:2]] == ["amy and bob", "amy"]
    assert out["cards"][0]["label"] == "Living room, rename or unpair"
    assert out["asked"] == ["/api/tvs/all", "/api/settings"]


def test_a_tv_that_is_on_shows_mediaman_on_its_screen_and_an_off_one_nothing() -> None:
    assert [c["lit"] for c in _run("wall")["cards"][:3]] == ["mediaman", "", "mediaman"]


def test_a_viewer_is_shown_their_own_tvs_and_no_title_of_what_plays_is_kept() -> None:
    out = _run("titles")
    assert out["asked"] == ["/api/tvs"]
    assert [(c["status"], c["lit"]) for c in out["cards"]] == [("Playing", "mediaman")]
    assert out["seen"] is False


def test_no_tvs_says_so() -> None:
    assert _run("empty") == "No TVs yet."


def test_a_list_that_did_not_load_can_be_tried_again() -> None:
    out = _run("unloaded")
    assert "Couldn’t load the TVs." in out["before"]
    assert out["after"] == 2


def test_the_list_is_read_on_each_showing_of_the_page_and_not_before() -> None:
    out = _run("reread")
    assert (out["started"], out["elsewhere"], out["asked"]) == (0, 0, 2)
    assert out["names"] == ["Living room", "Bedroom"]


def test_an_admin_can_unpair_each_person_of_a_shared_tv_and_a_viewer_only_themself() -> None:
    out = _run("menus")
    assert out["shared"] == ["Rename", "Unpair for amy", "Unpair for bob", "Unpair for everyone"]
    assert out["alone"] == ["Rename", "Unpair"]
    assert out["viewer"] == ["Rename", "Unpair"]


@pytest.mark.parametrize(
    ("args", "url", "words", "cards", "said"),
    [
        (
            {"n": 0, "label": "Unpair for bob"},
            "/api/tvs/1/people/bob",
            "It stays paired for amy. To come back, bob needs a new code.",
            [["Living room", "amy"], ["Bedroom", "amy"]],
            "Living room is unpaired for bob",
        ),
        (
            {"n": 0, "label": "Unpair for everyone"},
            "/api/tvs/1?everyone=1",
            "It stops playing, and needs a new code to come back.",
            [["Bedroom", "amy"]],
            "Living room is unpaired",
        ),
        (
            {"n": 1, "label": "Unpair"},
            "/api/tvs/2",
            "It stops playing, and needs a new code to come back.",
            [["Living room", "amy and bob"]],
            "Bedroom is unpaired",
        ),
        (
            {"n": 0, "label": "Unpair", "admin": False, "me": "bob"},
            "/api/tvs/1",
            "It stays paired for amy. To come back, you need a new code.",
            [["Bedroom", "amy"]],
            "Living room is unpaired",
        ),
    ],
)
def test_unpairing_asks_first_offers_no_undo_and_goes_to_its_own_address(
    args: dict[str, Any], url: str, words: str, cards: list[list[str]], said: str
) -> None:
    out = _run("unpair", **args)
    assert out["asked"]["deleted"] == 0
    assert out["asked"]["words"] == words
    assert out["deleted"] == [url]
    assert out["reauths"] == ["unpair a TV"]
    assert (out["open"], out["cards"], out["undo"]) == (False, cards, 0)
    assert out["toasts"] == [said]


def test_the_remote_lets_go_of_a_tv_that_was_unpaired() -> None:
    assert _run("unpair", n=1, label="Unpair")["dropped"] == [2]


def test_turning_the_question_down_unpairs_nothing() -> None:
    assert _run("unpairKept") == {"deleted": 0, "cards": 2}


def test_a_tv_already_gone_counts_as_unpaired_and_another_failure_keeps_the_question() -> None:
    gone = _run("unpairRefused", error="not_found", status=404)
    assert (gone["open"], gone["cards"]) == (False, 1)
    failed = _run("unpairRefused", error="boom", status=500)
    assert (failed["open"], failed["cards"]) == (True, 2)
    assert failed["toasts"] == ["Couldn’t unpair it. Try again."]


def test_a_tv_is_renamed_at_once_and_undo_puts_the_old_name_back() -> None:
    out = _run("rename")
    assert (out["before"], out["after"], out["open"]) == ("Bedroom", "Guest room", False)
    assert out["toasts"] == ["Renamed to Guest roomUndo"]
    assert out["undone"] == "Bedroom"
    assert out["patched"] == [
        ["/api/tvs/2", {"name": "Guest room"}],
        ["/api/tvs/2", {"name": "Bedroom"}],
    ]


def test_the_undo_of_a_name_since_replaced_sends_nothing() -> None:
    out = _run("olderRename", names=["Guest room", "Den"])
    assert (out["name"], out["patched"]) == ("Den", 2)
    assert "Nothing to undo: it has been changed since." in out["toasts"]


def test_a_name_typed_with_doubled_blanks_can_still_be_undone() -> None:
    out = _run("olderRename", names=["Guest   room"])
    assert (out["name"], out["patched"]) == ("Bedroom", 2)


def test_a_refused_name_stays_typed_and_says_why() -> None:
    out = _run("renameRefused")
    assert (out["open"], out["typed"], out["name"]) == (True, "***", "Bedroom")
    assert out["toasts"] == ["Type a name of 1 to 40 letters or numbers."]


def test_an_admin_s_chromecast_switch_is_saved_after_confirming_it_is_them() -> None:
    out = _run("cast")
    assert out["before"] == ["false", None]
    assert out["sent"] == [["/api/settings", {"google_cast_enabled": True}]]
    assert out["reauths"] == ["save these settings"]
    assert out["toasts"] == ["Chromecast is allowedUndo"]


def test_the_switch_shows_what_is_stored() -> None:
    assert _run("castStored") == "true"


def test_a_viewer_has_no_chromecast_switch_and_reads_no_settings() -> None:
    assert _run("viewerCast") == {"switches": 0, "asked": ["/api/tvs"]}


def test_everything_that_changes_something_is_marked_to_rest_while_offline() -> None:
    out = _run("marks")
    assert out["names"] == [True, True]
    assert (out["pair"], out["cast"], out["unpair"], out["next"]) == (
        [True],
        [True],
        [True],
        [True],
    )
    assert out["menu"] == [True] * 4
    assert out["digits"] == [True] * 6
    pair = TEMPLATE.read_text().split("data-tv-pair", 1)[1].split(">", 1)[0]
    assert "data-changes" in pair


def test_each_person_of_a_tv_is_shown_with_their_own_picture() -> None:
    faces = _run("faces")

    assert [face.split("&")[0] for face in faces] == ["/api/avatars/1?v=a", "/api/avatars/2?v=b"]
